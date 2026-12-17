import asyncio
import os
import logging
from typing import Dict, List, Optional

from core import llm
from core import chat_memory
from core.profile import load_profile
from core.prompts import render

logger = logging.getLogger("ChatAgent")

AUDIO = (".ogg", ".mp3", ".wav", ".m4a")

MIME_TYPES = {
    ".ogg": "audio/ogg",
    ".mp3": "audio/mp3",
    ".wav": "audio/wav",
    ".m4a": "audio/m4a",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}

class ChatAgent:
    """A general AI chatbot agent with conversational memory and multimodal (voice/image) support."""
    
    def __init__(self, memory_size: int = 15):
        self.memory_size = memory_size  # exchanges kept per user (each is a message and a reply)
        chat_memory.import_legacy()  # the old chat_memory.json, once

        # Personas come from the owner profile (config/profile.toml), never from code
        self.chat_settings = load_profile().chat

    def clear_memory(self, user_id: str):
        """Wipes the conversation history for a specific user."""
        chat_memory.clear(str(user_id))

    def _get_history(self, user_id: str) -> List[Dict[str, str]]:
        return chat_memory.history(str(user_id))

    def _add_to_history(self, user_id: str, role: str, text: str):
        # Keep only the last N exchanges to prevent context overflow
        chat_memory.add(str(user_id), role, text, keep=self.memory_size * 2)

    async def chat(
        self,
        user_id: int,
        message: Optional[str] = None,
        media_path: Optional[str] = None,
        persona: str = "Standard"
    ) -> str:
        """Answer a message. If it asks for one of the read-only actions (agents/general_chat/tools.py),
        run it and reply with its own output; otherwise chat. Blocking work runs in a worker thread."""
        from agents.general_chat import tools
        from core import voice

        spoken = None
        if media_path and media_path.lower().endswith(AUDIO) and not message and voice.available():
            # Transcribed here: the audio never leaves the machine, and the words are
            # handled like a typed message (so actions work by voice too)
            try:
                spoken = await asyncio.to_thread(voice.transcribe, media_path)
            except Exception as e:
                logger.warning(f"Local transcription failed, sending the audio to the LLM: {e}")
            if spoken is not None:
                if not spoken:
                    return "🎙️ I couldn't hear any words in that voice note."
                message, media_path = spoken, None

        reply = await self._answer(user_id, message, media_path, persona, tools)
        return f"🎙️ You said: {spoken}\n\n{reply}" if spoken else reply

    async def _answer(self, user_id, message, media_path, persona, tools) -> str:
        if message and not media_path and tools.maybe_action(message):
            choice = await asyncio.to_thread(tools.route, message)
            if choice.tool != "none":
                try:
                    reply, note = await tools.run(choice)
                except Exception as e:  # an action failing shouldn't end the conversation
                    logger.error(f"Chat action {choice.tool} failed: {e}")
                    reply, note = f"❌ That action failed: {e}", f"[tried {choice.tool}: failed]"
                if reply:
                    uid = str(user_id)
                    self._add_to_history(uid, "user", message)
                    self._add_to_history(uid, "assistant", note)  # a short note, not the output itself
                    return reply
        return await asyncio.to_thread(self._chat_sync, user_id, message, media_path, persona)

    def _chat_sync(
        self,
        user_id: int,
        message: Optional[str] = None,
        media_path: Optional[str] = None,
        persona: str = "Standard"
    ) -> str:
        """Blocking implementation: one call through the LLM gateway, with the earlier turns."""
        uid = str(user_id)
        history = [llm.Turn(role="user" if m["role"] == "user" else "assistant", text=m["content"])
                   for m in self._get_history(uid)]  # the table only holds these two roles

        media = []
        if media_path and os.path.exists(media_path):
            mime = MIME_TYPES.get(os.path.splitext(media_path)[1].lower())
            if not mime:
                return "❌ I can read photos (JPEG, PNG) and voice notes (OGG, MP3, WAV, M4A) only."
            with open(media_path, "rb") as f:
                media.append(llm.Media(mime=mime, data=f.read()))

        is_audio = bool(media) and media[0].kind == "audio"
        prompt = message or (render("chat.voice_note") if is_audio else "")
        seen_text = ""
        if media and media[0].kind == "image" and media_path:
            from core import ocr

            if ocr.available():
                try:
                    seen_text = ocr.read_text(media_path)
                except Exception as e:
                    logger.warning(f"OCR failed: {e}")
            if seen_text:
                prompt = (prompt + "\n\n" if prompt else "") + f"Text found in the image (OCR):\n{seen_text}"
        if not prompt and not media:
            return "No valid input provided."

        try:
            try:
                completion = llm.generate(
                    prompt, task="chat.chat_agent", system=self.chat_settings.persona(persona),
                    temperature=0.7, history=history, media=media,
                )
            except llm.NoProvider:
                if not (seen_text and media and media[0].kind == "image"):
                    raise
                # No available provider reads images: the text OCR found is enough to answer
                completion = llm.generate(
                    prompt, task="chat.chat_agent", system=self.chat_settings.persona(persona),
                    temperature=0.7, history=history,
                )
        except llm.LLMError as e:
            logger.error(f"Chat generation failed: {e}")
            return f"❌ AI encountered an error: {e}"

        reply = completion.text.strip()
        # Keep text only in memory: never the photo or audio itself
        if message:
            self._add_to_history(uid, "user", message)
        elif media:
            self._add_to_history(uid, "user", "[Sent an audio/media file]")
        self._add_to_history(uid, "assistant", reply)
        return reply
