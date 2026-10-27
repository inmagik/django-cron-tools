# myapp/management/commands/run_cron_like_task.py
import asyncio
from django.core.management.base import BaseCommand, CommandError
from django.core.management import call_command
from concurrent.futures import ThreadPoolExecutor


executor = ThreadPoolExecutor(8)


class Command(BaseCommand):
    help = "Runs a specified management command in a loop every minute without blocking."

    async def cron_loop(self):
        while True:
            executor.submit(call_command, "tick")
            await asyncio.sleep(60)

    def handle(self, *args, **options):
    
        # Run the main asyncio loop
        asyncio.run(self.cron_loop())
