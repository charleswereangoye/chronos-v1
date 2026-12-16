import os
import json
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from core import markets as markets_core

logger = logging.getLogger("AutonomousScheduler")

STATE_FILE = os.path.join(os.path.dirname(__file__), "scheduler_state.json")

class AutonomousScheduler:
    def __init__(self, application):
        self.app = application
        self._job_scraper = None
        self.running = False
        self._load_state()

    @property
    def job_scraper(self):
        # Created on first use so the jobs agent's dependencies load only when needed
        if self._job_scraper is None:
            from agents.job_seeking.job_scraper import JobScraper

            self._job_scraper = JobScraper()
        return self._job_scraper

    def _load_state(self):
        self.target_chat_id = None
        self.last_job_radar_time = None
        
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.target_chat_id = data.get("target_chat_id")
                    if data.get("last_job_radar_time"):
                        self.last_job_radar_time = datetime.fromisoformat(data["last_job_radar_time"])
            except Exception as e:
                logger.warning(f"Failed to load scheduler state: {e}")

    def _save_state(self):
        try:
            data = {
                "target_chat_id": self.target_chat_id,
                "last_job_radar_time": self.last_job_radar_time.isoformat() if self.last_job_radar_time else None
            }
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            logger.error(f"Failed to save scheduler state: {e}")

    def set_target_chat_id(self, chat_id: int):
        if self.target_chat_id != chat_id:
            self.target_chat_id = chat_id
            self._save_state()
            logger.info(f"Target chat ID set to: {chat_id}")

    async def run_autonomous_job_radar(self, force: bool = False):
        if not self.target_chat_id:
            logger.info("Scheduler: No active Telegram chat ID registered yet.")
            return

        now = datetime.now()
        if not force and self.last_job_radar_time:
            if now - self.last_job_radar_time < timedelta(hours=6):
                logger.info("Job radar already ran recently. Skipping.")
                return

        logger.info("Executing Autonomous Job Radar scan...")
        try:
            matches_text = await self.job_scraper.find_matches(force_refresh_profile=True)
            
            # Send notification
            header = "📡 *CHRONOS JOB RADAR: LATEST MATCHES*\n\n"
            msg = header + matches_text
            
            # Telegram character limit safety
            chunk_size = 4000
            if len(msg) > chunk_size:
                chunks = [msg[i:i+chunk_size] for i in range(0, len(msg), chunk_size)]
                for chunk in chunks:
                    await self.app.bot.send_message(
                        chat_id=self.target_chat_id,
                        text=chunk,
                        parse_mode="Markdown"
                    )
            else:
                await self.app.bot.send_message(
                    chat_id=self.target_chat_id,
                    text=msg,
                    parse_mode="Markdown"
                )
                
            self.last_job_radar_time = now
            self._save_state()
            logger.info("Autonomous Job Radar scan delivered to Telegram.")
        except Exception as e:
            logger.error(f"Autonomous Job Radar failed: {e}")

    async def run_autonomous_markets_radar(self, now: datetime | None = None):
        """Scan the strategy's symbols, only inside its session windows (config [schedule])."""
        if not self.target_chat_id:
            return
        from agents.markets_agent.strategy import load_strategy

        schedule = load_strategy().schedule
        now = now or datetime.now(timezone.utc)
        if not schedule.is_open(now):
            return
        try:
            markets_core.update_journal()  # outcomes of earlier ideas (uses the cached 5m candles)
        except Exception as e:
            logger.error(f"Journal update failed: {e}")
        paused = markets_core.circuit_breaker(now)
        if paused:
            logger.info(f"Market scanner paused: {paused}")
            return

        for symbol in schedule.symbols:
            try:
                result = await markets_core.scan(symbol, trigger="schedule")
                # Only alert for a setup ready for review that wasn't already shown recently
                if result.ok and result.setup and markets_core.should_alert(result.setup):
                    # Imported here to avoid a circular import with the bot module
                    from orchestrator.telegram_orchestrator import _remember_setup, format_markets_card

                    setup_id = _remember_setup(result.setup)
                    card_text, reply_markup = format_markets_card(result.setup, setup_id)
                    chart = result.setup.get("chart_path")
                    if chart and os.path.exists(chart):
                        try:
                            with open(chart, "rb") as f:
                                await self.app.bot.send_photo(chat_id=self.target_chat_id, photo=f, caption=f"{symbol}: what the code saw")
                        except Exception as e:
                            logger.warning(f"Couldn't send the chart: {e}")
                    await self.app.bot.send_message(
                        chat_id=self.target_chat_id,
                        text=f"🚨 *AUTONOMOUS SCANNER: SETUP FOUND* 🚨\n\n{card_text}",
                        parse_mode="Markdown",
                        reply_markup=reply_markup,
                    )
            except Exception as e:
                logger.error(f"Autonomous scan of {symbol} failed: {e}")

    async def run_reminders(self, now: datetime | None = None):
        """Send calendar reminders that are due. Off unless REMINDER_MINUTES is set."""
        if not self.target_chat_id:
            return
        from core import briefing as briefing_core

        async def send(text: str) -> None:
            await self.app.bot.send_message(chat_id=self.target_chat_id, text=text)

        try:
            await briefing_core.send_due_reminders(send, now)
        except Exception as e:
            logger.error(f"Calendar reminders failed: {e}")

    async def start_loop(self):
        """Main autonomous background loop running inside Podman."""
        self.running = True
        logger.info("Autonomous scheduler started in background.")
        
        # Initial catch-up after container boot
        await asyncio.sleep(5)
        if self.target_chat_id:
            logger.info("Performing startup catch-up scan for Job Radar...")
            await self.run_autonomous_job_radar(force=False)

        while self.running:
            try:
                await asyncio.sleep(300)  # Check every 5 minutes (300 seconds)
                now = datetime.now()
                
                # Market scanner: every 5 minutes, inside the strategy's session windows only
                await self.run_autonomous_markets_radar()

                # Calendar reminders (only if REMINDER_MINUTES is set)
                await self.run_reminders()
                
                # Run Job Radar every 6 hours
                if not self.last_job_radar_time or now - self.last_job_radar_time >= timedelta(hours=6):
                    await self.run_autonomous_job_radar()

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in scheduler loop: {e}")
                await asyncio.sleep(60)
