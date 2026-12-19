import time
from django.core.management.base import BaseCommand
from consultations.telegram_service import call_telegram_api, get_bot_token, process_telegram_update


class Command(BaseCommand):
    help = "Run Telegram bot in polling mode (handles messages and inline keyboard callbacks)."

    def handle(self, *args, **options):
        token = get_bot_token()
        if not token:
            self.stdout.write(self.style.ERROR("TELEGRAM_BOT_TOKEN is not configured in settings or .env."))
            self.stdout.flush()
            return

        # Register clean command list (best-effort)
        try:
            call_telegram_api(
                "setMyCommands",
                {
                    "commands": [
                        {"command": "start", "description": "شروع / منوی اصلی"},
                        {"command": "menu", "description": "نمایش منوی مشاور"},
                        {"command": "students", "description": "لیست دانش‌آموزان من"},
                        {"command": "login", "description": "ورود با نام کاربری و رمز عبور"},
                        {"command": "logout", "description": "خروج از حساب"},
                        {"command": "cancel", "description": "لغو عملیات فعلی"},
                    ]
                },
                timeout=15,
            )
        except Exception:
            pass

        self.stdout.write(self.style.SUCCESS("Starting Academy Telegram bot polling... Press Ctrl+C to stop."))
        self.stdout.flush()
        last_offset = 0
        consecutive_errors = 0

        while True:
            try:
                res = call_telegram_api(
                    "getUpdates",
                    {
                        "offset": last_offset,
                        "timeout": 20,
                        "allowed_updates": ["message", "callback_query"],
                    },
                )
                if res.get("ok"):
                    consecutive_errors = 0
                    for update in res.get("result", []):
                        update_id = update["update_id"]
                        last_offset = update_id + 1
                        try:
                            result = process_telegram_update(update)
                            self.stdout.write(f"Processed update {update_id}: {result}")
                            self.stdout.flush()
                        except Exception as e:
                            self.stdout.write(self.style.ERROR(f"Error processing update {update_id}: {e}"))
                            self.stdout.flush()
                else:
                    consecutive_errors += 1
                    wait_s = min(15, 2 * consecutive_errors)
                    self.stdout.write(
                        self.style.WARNING(f"getUpdates error (retry in {wait_s}s): {res.get('description')}")
                    )
                    self.stdout.flush()
                    time.sleep(wait_s)
            except KeyboardInterrupt:
                self.stdout.write(self.style.SUCCESS("\nStopped bot polling."))
                break
            except Exception as e:
                consecutive_errors += 1
                wait_s = min(15, 2 * consecutive_errors)
                self.stdout.write(self.style.ERROR(f"Polling loop exception (retry in {wait_s}s): {e}"))
                self.stdout.flush()
                time.sleep(wait_s)
