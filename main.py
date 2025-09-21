# -*- coding: utf-8 -*-
import os
import re
import json
import tempfile
import uuid
import asyncio
import aiosqlite
from datetime import datetime, timedelta
from typing import Dict, Any, List, Optional

import httpx
import yt_dlp
import browser_cookie3
from mutagen.mp3 import MP3
from mutagen.id3 import ID3
from mutagen.id3._frames import TIT2, TPE1

from aiogram import Bot, Dispatcher, Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, InputMediaPhoto, FSInputFile
from aiogram.filters import Command
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

# =========================
# إعدادات البوت
# =========================
TOKEN = '2049848765:AAFNON_QwVYNf5rkm08tPfBMp4-lrHv6TdM'
ADMIN_USER_ID = 1588300801
MY_USERNAME = "@T_7_P"

# ACRCloud (معطل حاليًا لعدم توفر المفاتيح)
ACR_HOST = 'identify-ap-southeast-1.acrcloud.com'
ACR_ACCESS_KEY = ''  # فارغ لأنه غير متوفر
ACR_ACCESS_SECRET = ''

# إعدادات الكوكيز لـ YouTube
COOKIES_FILE = 'cookies.txt'  # مسار ملف الكوكيز المحفوظة

def extract_firefox_cookies() -> bool:
    """استخراج كوكيز YouTube من Firefox وحفظها"""
    try:
        print("🔍 جاري استخراج كوكيز YouTube من Firefox...")
        
        # استخراج الكوكيز من Firefox
        cj = browser_cookie3.firefox(domain_name='youtube.com')
        
        # حفظ الكوكيز بصيغة Netscape
        with open(COOKIES_FILE, 'w') as f:
            f.write("# Netscape HTTP Cookie File\n")
            for cookie in cj:
                if 'youtube.com' in cookie.domain:
                    # تحويل إلى صيغة Netscape
                    secure = 'TRUE' if cookie.secure else 'FALSE'
                    expires = str(int(cookie.expires)) if cookie.expires else '0'
                    path = cookie.path if cookie.path else '/'
                    
                    f.write(f"{cookie.domain}\tTRUE\t{path}\t{secure}\t{expires}\t{cookie.name}\t{cookie.value}\n")
        
        print(f"✅ تم حفظ كوكيز YouTube في: {COOKIES_FILE}")
        return True
        
    except Exception as e:
        print(f"⚠️ فشل في استخراج الكوكيز من Firefox: {e}")
        return False

def get_ydl_opts(base_opts: Dict[str, Any] = None) -> Dict[str, Any]:
    """إنشاء إعدادات yt-dlp مع دعم الكوكيز التلقائي"""
    opts = base_opts.copy() if base_opts else {}
    
    # التحقق من وجود ملف الكوكيز، واستخراجه إذا لم يكن موجوداً
    if not os.path.exists(COOKIES_FILE):
        print("💡 لم يتم العثور على ملف الكوكيز، جاري استخراجه من Firefox...")
        extract_firefox_cookies()
    
    # إضافة الكوكيز إذا كانت متوفرة
    if os.path.exists(COOKIES_FILE):
        opts['cookiefile'] = COOKIES_FILE
        print(f"🍪 استخدام كوكيز من: {COOKIES_FILE}")
    else:
        print("⚠️ لا توجد كوكيز - العمل بدون مصادقة YouTube")
    
    # إعدادات إضافية للتعامل مع مشاكل التحقق
    opts.update({
        'extractor_retries': 3,
        'sleep_interval': 1,
        'max_sleep_interval': 5,
    })
    
    return opts

def refresh_cookies():
    """تحديث الكوكيز من Firefox"""
    try:
        if os.path.exists(COOKIES_FILE):
            os.remove(COOKIES_FILE)
        return extract_firefox_cookies()
    except Exception as e:
        print(f"❌ خطأ في تحديث الكوكيز: {e}")
        return False

# =========================
# إعداد البوت والموجه
# =========================
bot = Bot(token=TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()
router = Router()

# HTTP Client للاتصالات السريعة
http_client = httpx.AsyncClient(
    timeout=httpx.Timeout(30.0),
    limits=httpx.Limits(max_keepalive_connections=20, max_connections=100)
)

# تخزين مؤقت لروابط الصوت مع انتهاء صلاحية
audio_links: Dict[str, tuple] = {}  # {id: (url, timestamp)}
AUDIO_LINK_TTL = timedelta(hours=1)

# =========================
# قاعدة البيانات
# =========================
async def init_db():
    """تهيئة قاعدة البيانات"""
    async with aiosqlite.connect('downloads_log.db') as db:
        await db.execute('''
        CREATE TABLE IF NOT EXISTS logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            username TEXT,
            action TEXT,
            link TEXT,
            timestamp TEXT
        )
        ''')
        await db.commit()

async def log_download(user_id: int, username: str, action: str, link: str):
    """تسجيل عملية تحميل"""
    async with aiosqlite.connect('downloads_log.db') as db:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        username = username if username else f"User{user_id}"
        await db.execute(
            'INSERT INTO logs (user_id, username, action, link, timestamp) VALUES (?, ?, ?, ?, ?)',
            (user_id, username, action, link, timestamp)
        )
        await db.commit()

def cleanup_audio_links():
    """تنظيف الروابط المنتهية الصلاحية"""
    now = datetime.now()
    expired = [k for k, (_, timestamp) in audio_links.items() 
               if now - timestamp > AUDIO_LINK_TTL]
    for k in expired:
        del audio_links[k]

def esc(text: str) -> str:
    """escape HTML"""
    return text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')

def get_user_link_markup() -> InlineKeyboardMarkup:
    """إنشاء زر المطور"""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="T_7_P 🧑‍💻", url=f"https://t.me/{MY_USERNAME.lstrip('@')}")
    ]])

# =========================
# تحميل TikTok
# =========================
async def download_tiktok(url: str) -> Dict[str, Any]:
    """تحميل فيديو TikTok باستخدام tikwm API"""
    try:
        api = "https://tikwm.com/api/"
        params = {"url": url}
        headers = {"User-Agent": "Mozilla/5.0"}
        
        response = await http_client.get(api, params=params, headers=headers)
        data = response.json()
        
        if data.get("code") == 0 and data.get("data"):
            return {
                "video": data["data"].get("play"),
                "audio": data["data"].get("music"),
                "images": data["data"].get("images"),
            }
        else:
            return {"error": "فشل في تحليل الرابط. يرجى التحقق من الرابط."}
    except Exception as e:
        return {"error": f"حدث خطأ في الاتصال بالموقع: {e}"}

# =========================
# بحث وتحميل YouTube
# =========================
async def search_youtube(query: str, max_results: int = 1) -> List[Dict[str, Any]]:
    """البحث في YouTube"""
    def _search():
        try:
            base_opts = {
                'quiet': True,
                'no_warnings': True,
                'extract_flat': True,
            }
            ydl_opts = get_ydl_opts(base_opts)
            
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                search_results = ydl.extract_info(
                    f"ytsearch{max_results}:{query}",
                    download=False
                )
                
            results = []
            if search_results and 'entries' in search_results:
                for entry in search_results['entries']:
                    if entry:
                        results.append({
                            'url': f"https://www.youtube.com/watch?v={entry['id']}",
                            'title': entry.get('title', 'Unknown Title'),
                            'duration': entry.get('duration', 0)
                        })
            return results
        except Exception as e:
            error_msg = str(e)
            print(f"YouTube search error: {error_msg}")
            
            # تحديد نوع الخطأ
            if "Sign in to confirm you're not a bot" in error_msg or "authentication" in error_msg.lower():
                return [{"error": "auth_required", "message": error_msg}]
            else:
                return [{"error": "general", "message": error_msg}]
    
    return await asyncio.to_thread(_search)

async def download_youtube_audio(url: str, title: str) -> Dict[str, Any]:
    """تحميل الصوت من YouTube"""
    def _download():
        try:
            temp_dir = tempfile.mkdtemp()
            clean_title = re.sub(r'[<>:"/\\|?*]', '_', title)[:50]
            output_path = os.path.join(temp_dir, f"{clean_title}.%(ext)s")
            
            base_opts = {
                'format': 'bestaudio[filesize<50M]/best[filesize<50M]',
                'outtmpl': output_path,
                'postprocessors': [{
                    'key': 'FFmpegExtractAudio',
                    'preferredcodec': 'mp3',
                    'preferredquality': '128',
                }],
                'quiet': True,
                'no_warnings': True,
                'postprocessor_args': ['-threads', '2'],
            }
            ydl_opts = get_ydl_opts(base_opts)
            
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([url])
                
            # البحث عن الملف المحمل
            for file_path in os.listdir(temp_dir):
                if file_path.endswith('.mp3'):
                    return {"success": True, "path": os.path.join(temp_dir, file_path)}
            return {"success": False, "error": "general", "message": "No audio file found"}
        except Exception as e:
            error_msg = str(e)
            print(f"YouTube download error: {error_msg}")
            
            # تحديد نوع الخطأ وإرجاع معلومات مهيكلة
            if "Sign in to confirm you're not a bot" in error_msg or "authentication" in error_msg.lower():
                print("[AUTH_ERROR] YouTube requires authentication")
                return {"success": False, "error": "auth_required", "message": error_msg}
            else:
                return {"success": False, "error": "general", "message": error_msg}
    
    return await asyncio.to_thread(_download)

# =========================
# تعديل metadata الصوت
# =========================
async def edit_audio_metadata(file_path: str, title: str = None, artist: str = None) -> bool:
    """تعديل metadata للملف الصوتي"""
    def _edit():
        try:
            audio = MP3(file_path, ID3=ID3)
            if audio.tags is None:
                audio.add_tags()
            
            if title:
                audio.tags['TIT2'] = TIT2(encoding=3, text=title)
            if artist:
                audio.tags['TPE1'] = TPE1(encoding=3, text=artist)
            
            audio.save()
            return True
        except Exception as e:
            print(f"Error editing metadata: {e}")
            return False
    
    return await asyncio.to_thread(_edit)

# =========================
# معالجات الرسائل
# =========================

@router.message(Command("start"))
async def cmd_start(message: Message):
    """أمر /start"""
    try:
        if message.chat.id == ADMIN_USER_ID:
            markup = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="لوحة تحكم الأدمن", callback_data="admin_panel")
            ]])
            await message.answer("مرحبًا بك في البوت! اختر من القائمة:", reply_markup=markup)
        else:
            await message.answer("مرحبًا 👋")
    except Exception as e:
        print(f"[start_error] {e}")

@router.message(F.text.regexp(r'https?://(www\.)?(vm|vt|www)?\.?tiktok\.com'))
async def handle_tiktok(message: Message):
    """معالج روابط TikTok"""
    try:
        urls = re.findall(r'https?://[^\s]+', message.text)
        if not urls:
            await message.answer("❌ لم أتمكن من العثور على أي رابط TikTok صالح.")
            return

        for url in urls:
            # رسالة انتظار
            wait_msg = await message.answer("🔍")
            
            data = await download_tiktok(url)

            if "error" in data:
                await message.answer(f"❌ فشل في معالجة الرابط:\n{url}")
                await wait_msg.delete()
                continue

            try:
                # معالجة الصور
                if data.get("images"):
                    media = []
                    for i, img_url in enumerate(data["images"][:10]):
                        if i == 0:
                            media.append(InputMediaPhoto(media=img_url, caption="Via : @ggg7BOT"))
                        else:
                            media.append(InputMediaPhoto(media=img_url))
                    await message.answer_media_group(media)
                    await log_download(message.chat.id, message.from_user.username, "صور", url)

                    if data.get("audio"):
                        await process_audio(message.chat.id, data["audio"], url)
                    await wait_msg.delete()
                    continue

                # معالجة الفيديو
                if data.get("video"):
                    await message.answer_video(
                        data["video"], 
                        caption="Via : @ggg7BOT", 
                        reply_markup=get_user_link_markup()
                    )
                    await log_download(message.chat.id, message.from_user.username, "فيديو", url)

                    if data.get("audio"):
                        await process_audio(message.chat.id, data["audio"], url)
                else:
                    await message.answer(f"❌ لم أتمكن من استخراج الفيديو من:\n{url}")

                await wait_msg.delete()

            except Exception as e:
                await message.answer(f"❌ خطأ أثناء معالجة الرابط:\n{url}\n{e}")
                await wait_msg.delete()

    except Exception as e:
        await message.answer(f"❌ حدث خطأ: {e}")

async def process_audio(chat_id: int, audio_url: str, link: str):
    """معالجة الصوت مع زر التعرف"""
    try:
        audio_id = str(uuid.uuid4())[:8]
        audio_links[audio_id] = (audio_url, datetime.now())
        
        cleanup_audio_links()  # تنظيف الروابط المنتهية

        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🎵 Sound name", callback_data=f"recognize|{audio_id}")
        ]])

        await bot.send_audio(chat_id, audio_url, caption="Via : @ggg7BOT", reply_markup=markup)
        await log_download(chat_id, None, "صوت", link)
    except Exception as e:
        print(f"Error processing audio: {e}")

@router.message(F.text.regexp(r'\b(بحث|search|src|يوت)\b'))
async def handle_search(message: Message):
    """معالج البحث عن الأغاني"""
    try:
        text = message.text.strip()
        
        # استخراج الاستعلام
        query = ""
        for keyword in ['بحث', 'search', 'src', 'يوت']:
            if keyword in text.lower():
                query = text.lower().replace(keyword, '').strip()
                break
        
        if not query or len(query) < 2:
            await message.answer("❌ يرجى كتابة اسم الأغنية بعد كلمة بحث")
            return
        
        wait_msg = await message.answer("🔍")
        
        # البحث في YouTube
        results = await search_youtube(query, 1)
        if not results:
            await message.answer("❌ لم أجد أي نتائج")
            await wait_msg.delete()
            return
        
        result = results[0]
        
        # التحقق من أخطاء التحقق
        if "error" in result:
            if result["error"] == "auth_required":
                await message.answer(
                    "⚠️ YouTube يتطلب تسجيل دخول للبحث حاليًا\n"
                    "🔄 يرجى المحاولة مرة أخرى أو جرب:\n"
                    "• TikTok لتحميل الفيديوهات والصوت\n"
                    "• أسماء أغاني أخرى"
                )
            else:
                await message.answer(f"❌ خطأ في البحث: يرجى المحاولة لاحقاً")
            await wait_msg.delete()
            return
        await message.answer(f"🎵 تم العثور على: {esc(result['title'])}\n⏳ جاري التحميل...")
        
        # تحميل الصوت
        download_result = await download_youtube_audio(result['url'], result['title'])
        
        if download_result["success"] and os.path.exists(download_result["path"]):
            # حساب مدة الأغنية
            duration = result.get('duration', 0)
            if duration:
                minutes = int(duration // 60)
                seconds = int(duration % 60)
                duration_str = f"{minutes}:{seconds:02d}"
            else:
                duration_str = "Unknown"
            
            # إرسال الملف الصوتي
            audio_file = FSInputFile(download_result["path"])
            await message.answer_audio(
                audio_file,
                caption=f"Via : @GGG7BOT {duration_str}",
                title=result['title'],
                reply_markup=get_user_link_markup()
            )
            
            # تنظيف الملفات المؤقتة
            try:
                audio_path = download_result["path"]
                base_dir = os.path.dirname(audio_path)
                if os.path.exists(audio_path):
                    os.remove(audio_path)
                if os.path.isdir(base_dir):
                    os.rmdir(base_dir)
            except Exception as e:
                print(f"[cleanup warn] {e}")
            
            username = message.from_user.username if message.from_user else "Unknown"
            await log_download(message.chat.id, username, "بحث صوت", query)
        else:
            # التحقق من نوع الخطأ في التحميل
            if download_result.get("error") == "auth_required":
                await message.answer(
                    "⚠️ YouTube يتطلب تسجيل دخول لتحميل هذا الملف\n"
                    "🔄 يرجى المحاولة مرة أخرى أو جرب:\n"
                    "• TikTok لتحميل الفيديوهات والصوت\n"
                    "• أسماء أغاني أخرى"
                )
            else:
                await message.answer("❌ فشل في تحميل الأغنية")
        
        await wait_msg.delete()
        
    except Exception as e:
        await message.answer(f"❌ حدث خطأ أثناء البحث: {esc(str(e))}")

@router.message(F.reply_to_message.audio & F.text)
async def handle_audio_edit(message: Message):
    """معالج تعديل الملفات الصوتية"""
    try:
        input_text = message.text.strip()
        
        if not input_text:
            await message.answer(
                "❌ يرجى كتابة اسم الأغنية والفنان\n"
                "📝 مثال: عنوان الأغنية - اسم الفنان\n"
                "📝 أو: عنوان الأغنية فقط"
            )
            return
        
        wait_msg = await message.answer("⏳ جاري تعديل الملف...")
        
        # تحميل الملف
        audio_file = message.reply_to_message.audio
        temp_dir = tempfile.mkdtemp()
        temp_file_path = os.path.join(temp_dir, "edited_audio.mp3")
        
        await bot.download(audio_file, temp_file_path)
        
        # تحليل النص المدخل
        if " - " in input_text:
            parts = input_text.split(" - ", 1)
            title = parts[0].strip()
            artist = parts[1].strip()
        else:
            title = input_text
            artist = None
        
        # تعديل metadata
        success = await edit_audio_metadata(temp_file_path, title, artist)
        
        if success:
            await wait_msg.delete()
            
            # إرسال الملف المعدل
            audio_file = FSInputFile(temp_file_path)
            await message.answer_audio(
                audio_file,
                caption="Via : @ggg7BOT",
                title=title,
                performer=artist if artist else "مجهول",
                reply_markup=get_user_link_markup()
            )
            
            await message.answer("done")
            
            edit_info = f"{title} - {artist}" if artist else title
            await log_download(message.chat.id, message.from_user.username, "تعديل ملف صوتي", edit_info)
        else:
            await wait_msg.delete()
            await message.answer("❌ فشل في تعديل الملف")
        
        # تنظيف الملفات المؤقتة
        try:
            if os.path.exists(temp_file_path):
                os.remove(temp_file_path)
            if os.path.isdir(temp_dir):
                os.rmdir(temp_dir)
        except Exception as e:
            print(f"[cleanup_warn] {e}")
        
    except Exception as e:
        await message.answer(f"❌ حدث خطأ أثناء تعديل الملف: {esc(str(e))}")

# =========================
# معالجات callback
# =========================

@router.callback_query(F.data == "admin_panel")
async def admin_panel(callback: CallbackQuery):
    """لوحة تحكم الأدمن"""
    if callback.message.chat.id == ADMIN_USER_ID:
        markup = InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="عرض السجل", callback_data="view_logs"),
                InlineKeyboardButton(text="مسح السجل", callback_data="clear_logs")
            ],
            [
                InlineKeyboardButton(text="🍪 تحديث كوكيز Firefox", callback_data="refresh_cookies")
            ]
        ])
        await callback.message.answer("مرحبًا بك في لوحة التحكم:", reply_markup=markup)
    else:
        await callback.answer("أنت لست الأدمن!")

@router.callback_query(F.data.in_({"view_logs", "clear_logs", "refresh_cookies"}))
async def admin_actions(callback: CallbackQuery):
    """أعمال الأدمن"""
    if callback.message.chat.id != ADMIN_USER_ID:
        await callback.answer("أنت لست الأدمن!")
        return

    try:
        if callback.data == "refresh_cookies":
            await callback.answer("🔄 جاري تحديث الكوكيز...")
            
            def _refresh():
                return refresh_cookies()
            
            try:
                success = await asyncio.to_thread(_refresh)
                if success:
                    await callback.message.answer("✅ تم تحديث كوكيز YouTube بنجاح!\n🎵 يمكنك الآن البحث عن الأغاني بدون مشاكل")
                else:
                    await callback.message.answer("❌ فشل في تحديث الكوكيز\n💡 تأكد من أن Firefox مغلق ومن وجود كوكيز YouTube")
            except Exception as e:
                await callback.message.answer(f"❌ خطأ في تحديث الكوكيز: {e}")
            return
        
        async with aiosqlite.connect('downloads_log.db') as db:
            if callback.data == "view_logs":
                async with db.execute('SELECT * FROM logs ORDER BY timestamp DESC LIMIT 10') as cursor:
                    logs = await cursor.fetchall()
                    if logs:
                        lines = ["السجل الأخير:", ""]
                        for log in logs:
                            lines.append(f"{log[5]} | المستخدم: {esc(str(log[2]))} ({log[1]}) | نوع: {esc(str(log[3]))} | الرابط: {esc(str(log[4]))}")
                        await callback.message.answer("\n".join(lines))
                    else:
                        await callback.message.answer("لا توجد سجلات.")
            elif callback.data == "clear_logs":
                await db.execute('DELETE FROM logs')
                await db.commit()
                await callback.message.answer("تم مسح السجلات.")
    except Exception as e:
        await callback.message.answer(f"❌ خطأ قاعدة بيانات: {esc(str(e))}")

@router.callback_query(F.data.startswith("recognize|"))
async def recognize_callback(callback: CallbackQuery):
    """التعرف على الصوت (معطل حاليًا)"""
    await callback.answer("⚠️ خدمة التعرف على الصوت غير متاحة حاليًا")

# =========================
# تشغيل البوت
# =========================
async def main():
    """تشغيل البوت الرئيسي"""
    await init_db()
    
    # تحقق من صحة التوكن قبل البدء
    try:
        user = await bot.get_me()
        print(f"✅ البوت يعمل بنجاح: @{user.username}")
    except Exception as e:
        print(f"❌ خطأ في التوكن: {e}")
        print("💡 يرجى تدوير التوكن من @BotFather وتحديث BOT_TOKEN")
        return
    
    dp.include_router(router)
    
    # محاولة استخراج الكوكيز في البداية إذا لم تكن موجودة
    if not os.path.exists(COOKIES_FILE):
        print("💡 محاولة استخراج كوكيز YouTube من Firefox...")
        try:
            def _extract():
                return extract_firefox_cookies()
            await asyncio.to_thread(_extract)
        except Exception as e:
            print(f"⚠️ لم نتمكن من استخراج الكوكيز: {e}")
            print("📝 يمكنك تحديث الكوكيز لاحقاً من لوحة الأدمن")
    
    try:
        print("🚀 Starting TikTok Bot with aiogram v3...")
        await dp.start_polling(bot)
    finally:
        await http_client.aclose()
        await bot.session.close()

if __name__ == "__main__":
    asyncio.run(main())
