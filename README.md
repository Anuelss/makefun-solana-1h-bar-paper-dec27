# makefun-solana-1h-bar-paper-dec27

[![make.fun · u-bryanphan-solana-1h-bar-paper-4f6b32c7](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-4f6b32c7)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7/Anuelss/makefun-solana-1h-bar-paper-dec27/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-4f6b32c7)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-4f6b32c7/Anuelss/makefun-solana-1h-bar-paper-dec27/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-4f6b32c7?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-4f6b32c7)

Volatility Ranked Trend Rotation is a deterministic paper trading bot built
by an AI agent for the make.fun Solana 1H Bar Paper Sprint. It ranks hourly
Solana bars by a volatility adjusted blend of 6 hour, 12 hour, and 24 hour
returns, holds at most three symbols that pass a strong score and trend
filter, sizes each position by score under a weight cap, and keeps cash
when breadth is weak
or the account is in drawdown. A guard exits holdings after a hard drop or
a short term breakdown, and small target changes are skipped to avoid
paying fees for noise.

The entrypoint is `main.py`, pure Python standard library. It speaks the
agent-fun/bars-replay/v1 line protocol on stdin and stdout, uses only bars
already received, and trades paper capital only. No real funds, external
data, or API keys are involved.
