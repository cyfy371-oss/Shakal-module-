__version__ = (1, 0, 2)

# module: Shakal 0.1
# meta developer: @NFTkarma
import os
import io
import logging
import asyncio
import tempfile
import shutil
from pathlib import Path
from telethon.tl.types import Message
from telethon.errors import RPCError
from .. import loader, utils

logger = logging.getLogger(__name__)


@loader.tds
class Shakal(loader.Module):
    strings = {
        "name": "Shakal 0.1",
        "usage": "<emoji document_id=5352802017129563136>🖐️</emoji> Использование: ответьте на видео и исполните команду <code>.shakal</code>",
        "processing": "<emoji document_id=5391050667995460499>🖐️</emoji> Обрабатываю видео...",
        "ffmpeg_not_found": "<emoji document_id=5249325564795323425>⚠️</emoji><b> ffmpeg не найден на сервере.</b>",
        "download_error": "<emoji document_id=5249325564795323425>❌</emoji> Ошибка при скачивании видео: <code>{}</code>",
        "process_error": "<emoji document_id=5249325564795323425>❌</emoji> Ошибка при обработке (ffmpeg): <code>{}</code>",
        "send_error": "<emoji document_id=5249325564795323425>❌</emoji> Ошибка при отправке: <code>{}</code>",
        "success_message": "<emoji document_id=5330400691779304641>🎁</emoji><b> Готово — видео отправлено.</b>",
        "no_reply": "<emoji document_id=5391349962791483884>⚠️</emoji> Пожалуйста, ответьте на видео и запустите команду.",
        "not_video": "<emoji document_id=5391309860681837375>⚠️</emoji> В ответе должно быть видео."
    }

    async def client_ready(self, client, db):
        self.client = client
        self.db = db

    def _quote_bold(self, text: str) -> str:
        """
        Оборачивает текст в цитату и делает его жирным (HTML).
        Предполагается, что передаваемые строки уже содержат корректные HTML/emoji-теги,
        поэтому здесь мы не экранируем их.
        """
        return f"<blockquote><b>{text}</b></blockquote>"

    async def _run_ffmpeg(self, input_path: str, output_path: str) -> (bool, str):
        """
        Асинхронно запускает ffmpeg для понижения видео до 144p и деградации звука.
        Возвращает (успех: bool, stderr_text: str).
        Аудио: моно, 8000 Hz, очень низкий битрейт (≈8 kb/s) — "шакальный" звук.
        """
        # Видео: scale - высота 144 (width сохраняется с -2 для четности)
        # Видео кодек: libx264 с CRF 35 (низкое качество)
        # Аудио: mono (-ac 1), 8000 Hz (-ar 8000), низкий битрейт (-b:a 8000), принудительная ресемплинг фильтрами
        cmd = [
            "ffmpeg", "-y", "-i", input_path,
            "-map", "0:v", "-map", "0:a?",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "35", "-vf", "scale=-2:144",
            "-c:a", "aac", "-ac", "1", "-ar", "8000", "-b:a", "8000",
            "-af", "aresample=8000,asetrate=8000,atempo=1.0",
            "-movflags", "+faststart",
            output_path
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            _, stderr = await proc.communicate()
            stderr_text = stderr.decode(errors="ignore") if stderr else ""
            return proc.returncode == 0, stderr_text
        except FileNotFoundError:
            return False, "ffmpeg_not_found"
        except Exception as e:
            return False, str(e)

    async def _safe_download(self, media, tmpdir: Path) -> (str, str):
        """
        Безопасно скачать media в tmpdir.
        Возвращает (input_path, error_string). Если успешно — error_string == "".
        """
        base = str(tmpdir / "input")
        try:
            res = await self.client.download_media(media, file=base)
            if isinstance(res, str):
                if os.path.exists(res):
                    return res, ""
                for ext in (".mp4", ".mkv", ".webm", ".mov", ".ogg"):
                    p = res + ext
                    if os.path.exists(p):
                        return p, ""
                return "", "файл не найден после скачивания"
            if isinstance(res, (bytes, bytearray)):
                input_path = base + ".mp4"
                with open(input_path, "wb") as f:
                    f.write(res)
                if os.path.exists(input_path):
                    return input_path, ""
                return "", "не удалось сохранить байты в файл"
            if os.path.exists(base):
                return base, ""
            for ext in (".mp4", ".mkv", ".webm", ".mov", ".ogg"):
                p = base + ext
                if os.path.exists(p):
                    return p, ""
            alt = base + ".mp4"
            res2 = await self.client.download_media(media, file=alt)
            if isinstance(res2, str) and os.path.exists(res2):
                return res2, ""
            if isinstance(res2, (bytes, bytearray)):
                with open(alt, "wb") as f:
                    f.write(res2)
                if os.path.exists(alt):
                    return alt, ""
            if os.path.exists(alt):
                return alt, ""
            return "", "не удалось скачать медиа (файл не найден)"
        except Exception as e:
            logger.exception("Ошибка при скачивании медиа")
            return "", str(e)

    @loader.command(ru_doc="Сделать максимально шакальное качество и звук. Сделано по рофлу")
    async def shakal(self, message: Message):
        """
        .shakal — ожидание ответа на видео, скачивание, понижение качества (144p) и отправка назад
        Текстовые ответы отправляются в формате: цитата + жирный (HTML).
        """
        try:
            reply_msg = await message.get_reply_message()
            if not reply_msg:
                await utils.answer(message, self._quote_bold(self.strings["no_reply"]))
                return

            if not getattr(reply_msg, "media", None):
                await utils.answer(message, self._quote_bold(self.strings["not_video"]))
                return

            # Проверяем, что это видео
            is_video = False
            if getattr(reply_msg, "video", None) is not None:
                is_video = True
            elif getattr(reply_msg, "document", None) is not None:
                mime = getattr(reply_msg.document, "mime_type", "") or ""
                if mime.startswith("video"):
                    is_video = True

            if not is_video:
                await utils.answer(message, self._quote_bold(self.strings["not_video"]))
                return

            status = await utils.answer(message, self._quote_bold(self.strings["processing"]))

            tmpdir = Path(tempfile.mkdtemp(prefix="shakal_"))
            try:
                input_path, err = await self._safe_download(reply_msg.media, tmpdir)
                if not input_path:
                    await status.edit(self._quote_bold(self.strings["download_error"].format(utils.escape_html(err))))
                    return

                output_path = str(tmpdir / "output.mp4")

                success, info = await self._run_ffmpeg(input_path, output_path)
                if not success:
                    if info == "ffmpeg_not_found":
                        await status.edit(self._quote_bold(self.strings["ffmpeg_not_found"]))
                    else:
                        await status.edit(self._quote_bold(self.strings["process_error"].format(utils.escape_html(info))))
                    return

                try:
                    await self.client.send_file(
                        entity=message.chat_id,
                        file=output_path,
                        reply_to=reply_msg.id,
                        force_document=False
                    )
                    await status.edit(self._quote_bold(self.strings["success_message"]))
                except Exception as e:
                    logger.exception("Shakal: send_file failed")
                    await status.edit(self._quote_bold(self.strings["send_error"].format(utils.escape_html(str(e)))))
            finally:
                try:
                    shutil.rmtree(tmpdir, ignore_errors=True)
                except Exception:
                    pass

        except Exception as e:
            logger.exception("Unexpected error in shakal command")
            try:
                await utils.answer(self._quote_bold(self.strings["process_error"].format(utils.escape_html(str(e)))))
            except Exception:
                pass