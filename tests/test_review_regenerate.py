"""Regenerating a social draft from the review step (orchestrator/telegram_orchestrator.py)."""

from unittest.mock import AsyncMock, MagicMock


async def test_regenerating_an_unknown_draft_type_explains_instead_of_crashing():
    # Found by the type check: an unknown draft type left new_draft unset (UnboundLocalError)
    from orchestrator import telegram_orchestrator as bot

    update = MagicMock()
    update.message.text = "🔄 Regenerate"
    update.message.reply_text = AsyncMock()
    context = MagicMock()
    context.user_data = {"draft": {"type": "carousel"}}
    state = await bot.review_post_handler(update, context)
    said = [c.args[0] for c in update.message.reply_text.call_args_list]
    assert any("can't be regenerated" in s for s in said)
    assert state == bot.SOCIAL_MENU
