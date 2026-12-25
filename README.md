# BallRoller

A physics ball speedrun game for **Android** and **PS Vita**: roll fast, find the line, beat the medals and
build your own tracks.

**[Download the newest build](https://github.com/Swisha33/BallRoller-releases/releases/latest)**

## Android

Open `BallRoller.apk` on your device and allow installing from this source.

## PS Vita (HENkaku / Ensō)

1. Copy `BallRoller.vpk` to the Vita and install it with **VitaShell**.
2. The game needs `ur0:data/libshacccg.suprx`, like other homebrew that compiles shaders on the console.

## Updates

Install it once: after that the game loads new versions itself (Settings > Updates). `android.pck`, `vita.pck`
and `update.json` in the release are only for that.

## Licences

See [THIRD_PARTY.md](THIRD_PARTY.md) for the engine, the Vita port and the font.

## Leaderboards

The world leaderboards of the game live in this repository, on the branch
[`scores`](../../tree/scores): one small file per track and one per run.
The game sends a new best time here by itself; the job in
`.github/workflows/scores.yml` checks it (`scores/process.py`) and puts it on
the board about a minute later. Issues titled "run ..." are such runs and
close by themselves. Tracks that players share from the
track editor arrive the same way ("track ...") and are stored in `tracks/` on that branch. For a bug report or an idea, open a normal issue.
