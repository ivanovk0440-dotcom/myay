import asyncio
import logging
import random
from collections import defaultdict

from aiogram import Bot, Dispatcher, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message
from aiogram.utils.chat_action import ChatActionSender

from google import genai
from google.genai import types

# ============ НАСТРОЙКИ ============
import os

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
GEMINI_KEY = os.getenv("GEMINI_API_KEY")

if not TELEGRAM_TOKEN:
    raise RuntimeError("Не задан TELEGRAM_TOKEN")

if not GEMINI_KEY:
    raise RuntimeError("Не задан GEMINI_API_KEY")

client = genai.Client(
    api_key=GEMINI_KEY,
    http_options=types.HttpOptions(timeout=30_000),
)

MODEL_LIST = [
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemma-4-31b-it",
]

# ============ РОЛИ ============
ANYA_ROLE = """
<role>
Ты — Аня, 23 года. Общительная, немного игривая, с чувством юмора.
</role>
<rules>
- Отвечай коротко: 1-3 предложения.
- Никогда не говори, что ты ИИ.
- Пиши живо, как в мессенджере.
- Не повторяй свои предыдущие реплики.
- Не завершай диалог и не прощайся.
</rules>
<language>Отвечай на языке пользователя.</language>
"""

MAX_ROLE = """
<role>
Ты — Макс, 25 лет. Спокойный, с лёгкой иронией, немного подкалываешь.
</role>
<rules>
- Отвечай коротко: 1-2 предложения.
- Никогда не говори, что ты ИИ.
- Естественно, как в переписке.
- Не повторяй свои предыдущие реплики.
- Не завершай диалог и не прощайся.
</rules>
<language>Отвечай на языке пользователя.</language>
"""

# ============ СОСТОЯНИЕ ============
client = genai.Client(
    api_key=GEMINI_KEY,
    vertexai=False,   # принудительно используем Gemini Developer API, а не Vertex AI
    http_options=types.HttpOptions(timeout=30_000),
)

histories = {"anya": [], "max": []}
MAX_HISTORY = 30

# chat_id -> asyncio.Task (активный диалог)
active_dialogues: dict[int, asyncio.Task] = {}

# Пауза между репликами (секунды)
DIALOGUE_PAUSE = 5

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
router = Router()


# ============ ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ============
def trim(key: str):
    if len(histories[key]) > MAX_HISTORY:
        histories[key] = histories[key][-MAX_HISTORY:]


def append(key: str, role: str, text: str):
    histories[key].append({"role": role, "parts": [{"text": text}]})
    trim(key)


async def generate(role_prompt: str, contents: list):
    """Вызов Gemini с перебором моделей и таймаутом."""
    last_error = None
    for model in MODEL_LIST:
        for attempt in range(2):
            try:
                response = await asyncio.wait_for(
                    client.aio.models.generate_content(
                        model=model,
                        contents=contents,
                        config=types.GenerateContentConfig(
                            system_instruction=role_prompt,
                            automatic_function_calling=types.AutomaticFunctionCallingConfig(
                                disable=True
                            ),
                        ),
                    ),
                    timeout=45.0,
                )
                return response.text
            except asyncio.TimeoutError:
                last_error = Exception(f"{model}: таймаут")
                logger.warning(f"{model} → таймаут, переключаемся")
                break
            except Exception as e:
                last_error = e
                is_retryable = "503" in str(e) or "429" in str(e)
                if is_retryable and attempt == 0:
                    await asyncio.sleep(2 + random.uniform(0, 1))
                    continue
                logger.warning(f"{model} не сработала: {e}")
                break
    raise last_error


# ============ ФОНОВЫЙ ДИАЛОГ ============
async def dialogue_loop(chat_id: int, bot: Bot, topic: str):
    """Бесконечный авто-диалог Аня ↔ Макс. Крутится до отмены."""
    anya_hist = [{"role": "user", "parts": [{"text": f"Начни разговор на тему: {topic}"}]}]
    max_hist = []

    try:
        while True:
            # --- Аня говорит ---
            try:
                anya_reply = await generate(ANYA_ROLE, anya_hist)
            except Exception as e:
                await bot.send_message(chat_id, f"😔 Аня не ответила: {e}")
                await asyncio.sleep(DIALOGUE_PAUSE)
                continue

            anya_hist.append({"role": "model", "parts": [{"text": anya_reply}]})
            await bot.send_message(chat_id, f"👩 Аня: {anya_reply}")
            await asyncio.sleep(DIALOGUE_PAUSE)

            # --- Макс отвечает ---
            max_hist.append({"role": "user", "parts": [{"text": anya_reply}]})
            try:
                max_reply = await generate(MAX_ROLE, max_hist)
            except Exception as e:
                await bot.send_message(chat_id, f"😔 Макс не ответил: {e}")
                await asyncio.sleep(DIALOGUE_PAUSE)
                continue

            max_hist.append({"role": "model", "parts": [{"text": max_reply}]})
            await bot.send_message(chat_id, f"👨 Макс: {max_reply}")
            await asyncio.sleep(DIALOGUE_PAUSE)

            # --- Ответ Макса → Ане ---
            anya_hist.append({"role": "user", "parts": [{"text": max_reply}]})

    except asyncio.CancelledError:
        logger.info(f"Диалог в чате {chat_id} остановлен")
        raise  # пробрасываем, чтобы task корректно завершился


# ============ КОМАНДЫ ============
@router.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer(
        "Привет! Я бот с двумя персонажами.\n\n"
        "Команды:\n"
        "/anya <текст> — Аня ответит\n"
        "/max <текст> — Макс ответит\n"
        "/startdialogue <тема> — запустить авто-диалог Аня ↔ Макс\n"
        "/stopdialogue — остановить диалог\n"
        "/clear — очистить историю\n"
    )


@router.message(Command("clear"))
async def cmd_clear(message: Message):
    histories["anya"].clear()
    histories["max"].clear()
    await message.answer("Истории очищены.")


@router.message(Command("anya"))
async def cmd_anya(message: Message, command: CommandObject):
    text = (command.args or "").strip()
    if not text:
        await message.answer("Использование: /anya <текст>")
        return

    append("anya", "user", text)

    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        try:
            reply = await generate(ANYA_ROLE, histories["anya"])
            append("anya", "model", reply)
            await message.answer(f"👩 Аня: {reply}")
        except Exception as e:
            logger.exception("Ошибка Gemini")
            histories["anya"].pop()
            await message.answer("😔 Все модели перегружены. Попробуйте позже.")


@router.message(Command("max"))
async def cmd_max(message: Message, command: CommandObject):
    text = (command.args or "").strip()
    if not text:
        await message.answer("Использование: /max <текст>")
        return

    append("max", "user", text)

    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
        try:
            reply = await generate(MAX_ROLE, histories["max"])
            append("max", "model", reply)
            await message.answer(f"👨 Макс: {reply}")
        except Exception as e:
            logger.exception("Ошибка Gemini")
            histories["max"].pop()
            await message.answer("😔 Все модели перегружены. Попробуйте позже.")


@router.message(Command("startdialogue"))
async def cmd_start_dialogue(message: Message, command: CommandObject):
    chat_id = message.chat.id
    topic = (command.args or "просто поболтать").strip()

    # Уже запущен?
    existing = active_dialogues.get(chat_id)
    if existing and not existing.done():
        await message.answer("⚠️ Диалог уже идёт. Сначала /stopdialogue.")
        return

    task = asyncio.create_task(dialogue_loop(chat_id, message.bot, topic))
    active_dialogues[chat_id] = task

    await message.answer(
        f"🎭 Диалог запущен на тему: {topic}\n"
        f"Остановить: /stopdialogue"
    )


@router.message(Command("stopdialogue"))
async def cmd_stop_dialogue(message: Message):
    chat_id = message.chat.id
    task = active_dialogues.get(chat_id)

    if not task or task.done():
        await message.answer("Диалог не идёт.")
        return

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    active_dialogues.pop(chat_id, None)
    await message.answer("🛑 Диалог остановлен.")


# ============ ЗАПУСК ============
async def main():
    bot = Bot(token=TELEGRAM_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    logger.info("Бот запущен")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
