# Capitulation Ladder Inventory — Solana 1H Bar Paper Sprint (Dec 26)

[![make.fun bounty](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-00ada55c.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-00ada55c/Mardanyxyz/solana1h-00ada55c-v2/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-00ada55c/Mardanyxyz/solana1h-00ada55c-v2/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c)

Entry for the make.fun bounty
[Solana 1H Bar Paper Sprint (Dec 26)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-00ada55c)
(`u-bryanphan-solana-1h-bar-paper-00ada55c`): a deterministic, long-only
paper-trading bot on the `solana-bars-1h` template (`bars-forward-72h`,
ranked by net PnL over an unseen 72-hour final window).

## Mechanism

An inventory/ladder architecture rather than a signal sleeve:

- **Ladder accumulation** — each of the 7 assets (FARTCOIN, JITOSOL, POPCAT,
  RAY, SOL, WETH, WIF) takes a first tranche when it trades at least 4.5%
  below its rolling 24h anchor with a vol-normalised washout z-score of at
  least 0.8 (tranche size grows with z), then adds growing tranches at each
  further 1.1% step below the last fill, capped at 24.5% weight per asset.
- **Recovery confirmation** — a smaller tranche when an asset has bounced at
  least 2% off its 24h low while still well below its anchor.
- **Band harvest** — inventory is shed in fixed bands above weighted-average
  cost (half at +3%, 60% of the remainder at +8%), with a 3% trailing exit
  on what is left, a 42-bar time stop and a 16% hard stop.
- **Bull participation** — only under strict breadth confirmation (basket
  12h return above +3.5% with at least 6 of 7 assets up) does it hold the
  low-vol assets (WETH, SOL, JITOSOL) at 9% each.
- **Quiet-window probe** — if a calm window has produced almost no trades
  by bar 54, small probe positions in the low-vol assets guarantee the
  8-trade minimum.

Parameters are plateau/consensus values chosen for robustness across dev
subwindows, not a single dev optimum; the final window is unseen, so the
bot contains no schedule playback or dev-bar fitting. Causal only: every
decision uses bars up to the current close and fills at the next open.

## Layout

- `main.py` — the bot (Python 3, standard library only)
- `vendor/makefun_bars.py` — the kit's `agent-fun/bars-replay/v1` shim
- `prompt.txt` — the builder instructions this entry was built from

## License

MIT — see [LICENSE](LICENSE).
