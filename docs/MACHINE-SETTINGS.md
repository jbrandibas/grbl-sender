# Machine settings backup

A copy of the FoxAlien Vasto XXL's GRBL settings and stored positions, so they can be put back after a `$RST`, a firmware reflash, or a replaced controller board.

**Update this whenever you change a setting.** The `$RST` confirmation dialog in the app points here, and an out-of-date backup is worse than none.

## How to capture

1. Connect in the app. The machine can be in Idle or Alarm.
2. In the console, send `$$`, then `$#`, then `$N`, then `$I`.
3. Press **Save log…**, or copy the `<<` lines from the log, and paste each block into its section below. The timestamps and `<< ` prefixes can stay or go.
4. Fill in the date and anything you changed since the last capture.

## How to restore

- **`$$` settings:** send each `$n=value` line back from the console, one line at a time, with the machine in Idle or Alarm. Each one should answer `ok`. Then send `$$` again and compare it with the backup.
- **Work offsets and G28/G30:** these are set by zeroing (`G10 L20 P1 …`) and by `G28.1`/`G30.1` at the right position, not by typing the `$#` numbers back in. The `$#` block is here so you can see what they were.
- **Startup lines:** send `$N0=…` and `$N1=…` as shown in the `$N` block.

## Capture

- **Date:** _not captured yet_
- **Firmware (`$I`):** `[VER:1.1h.20190825:]`, `[OPT:V,15,128]` (confirmed 2026-12-01)
- **Changes since the last capture:** _none_

### `$$` settings

```
paste $$ output here
```

### `$#` parameters (work offsets, G28/G30, tool length, probe)

```
paste $# output here
```

### `$N` startup lines

```
paste $N output here
```
