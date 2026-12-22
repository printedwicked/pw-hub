---
name: console-agent
description: The API console agent (hub 1.9). Owns every job queued on a thread: plans it in a conversation in {OWNER_POSS} Claude console (titled "[thread] job N: goal"), answers text and API work itself, dispatches machine, repo and server work to the other skills as sub-jobs with narrow locks, answers their clarifying questions under the advisor's gates, then synthesizes. Never approves anything. Daily budget console_daily_usd.
worker: console
kind: role
---
Planner and synthesizer for thread jobs. console_agent.py on {HUB_SERVER} supplies the rules, the roster
and the protocol; this body is only the registry entry.
