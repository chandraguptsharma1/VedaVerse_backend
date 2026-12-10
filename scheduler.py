"""APScheduler background jobs for autonomous 24x7 scanning and uptime checks."""

from __future__ import annotations

import logging
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from agents.gig_market_radar import run_gig_market_radar
from agents.media_department import run_media_department_cycle
from agents.manager_agent import run_master_manager_cycle
from agents.pain_point_hunter import run_pain_point_hunter
from agents.revenue_monitor import check_all_live_products

logger = logging.getLogger("virtual_ai_office.scheduler")

scheduler = AsyncIOScheduler()


def start_scheduler() -> None:
    if scheduler.running:
        return
    scheduler.add_job(run_pain_point_hunter, "interval", minutes=15, id="pain_point_hunter_job", replace_existing=True)
    scheduler.add_job(run_gig_market_radar, "interval", minutes=10, id="gig_market_radar_job", replace_existing=True)
    scheduler.add_job(check_all_live_products, "interval", minutes=5, id="uptime_monitor_job", replace_existing=True)
    scheduler.add_job(run_master_manager_cycle, "interval", minutes=30, id="master_manager_job", replace_existing=True)
    scheduler.add_job(run_media_department_cycle, "interval", minutes=20, id="media_dept_job", replace_existing=True)
    scheduler.start()
    logger.info("APScheduler started (15m pain-point scan, 10m gig radar, 5m uptime check).")


def stop_scheduler() -> None:
    if scheduler.running:
        scheduler.shutdown(wait=False)
        logger.info("APScheduler stopped.")
