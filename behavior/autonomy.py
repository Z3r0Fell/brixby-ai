"""Autonomy loop — legacy module.

The active autonomy loop now lives in api/main.py (autonomy_loop()).
This module is preserved for any external imports but the loop() function
here is NOT started — use api/main.py's lifespan instead.
"""
import asyncio
from core.orchestrator import decide_and_act
from behavior.learning import frequent


async def loop():
    """Deprecated: use autonomy_loop() in api/main.py instead."""
    while True:
        for event_name in frequent():
            try:
                await decide_and_act(event_name)
            except Exception as e:
                print(f"autonomy loop error: {e}")
        await asyncio.sleep(60)
