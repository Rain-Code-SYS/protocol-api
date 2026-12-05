# FIRMWARE_ZERO_PATCH (DRAFT) - `ZERO_ENC;<counts>` command

Status: draft proposal only. The reference firmware (`reference/low-lvl/.../PROJECT_STUDIO3`) is READ-ONLY for this project and is NOT modified. The host side is gated by env `FIRMWARE_ZERO_ENC` (default `0`).

## Why

- The firmware computes needle depth from the raw `enc1_val` with no offset: `needle_haptic.c:149` (`x = enc1_count * ENC1_MM_PER_COUNT`). The host zero (`offset`, `home_val`) only exists on the PC.
- Host rule (MIGRATION_SPEC section 10 A): Set Zero of `Linear_INS` is done at the hard stop with `home_val = -10 mm`, so host displays `x = -10 mm` there. The firmware, however, counts `enc1_val = 0` at power-up, wherever the needle happens to be. Unless the firmware is told, the force/skin position (x = 0 at skin) and the host depth disagree by `offset`.
- Today the only available command is `RESET_MEM` (`main.c:174`): it calls `Haptic_ResetMemory()` (x_mm, v_mms, x_max, prev_x_mm = 0) but does not move `enc1_val`. It cannot align the two.
- `ZERO_ENC;<counts>` sets `enc1_val = <counts>` (NOT 0) so firmware x == host x, then resets the haptic memory.

`<counts>` = `home_counts(Linear_INS, home_val, cpr)` = `round((2*home_val/D)/(2*pi)*cpr)`, D = 19.01 mm, cpr = 2400 (Linear, E38-S6-600) -> for `home_val = -10` this is **-402**.

## Host behaviour

On Set Zero of `Linear_INS` (`encoder_service.EncoderService.zero`, also returned as `command` so the browser/Web Serial can send it):

| `FIRMWARE_ZERO_ENC` | command queued |
|---|---|
| `1` (patched firmware) | `ZERO_ENC;<home_counts>\n` |
| `0` / unset (stock firmware) | `RESET_MEM\n` (known limitation: firmware depth is still raw `enc1`) |

## Proposed patch for `main.c` (inside `if (command_ready)`, after the `RESET_MEM` branch)

```c
#include <stdlib.h>   /* strtol */
#include <errno.h>

#define ZERO_ENC_MIN  (-1000000L)   /* sanity range, counts */
#define ZERO_ENC_MAX  ( 1000000L)

        else if (strncmp(cmd_copy, "ZERO_ENC;", 9) == 0)
        {
            char *end = NULL;
            errno = 0;
            long counts = strtol(cmd_copy + 9, &end, 10);
            int ok = (end != cmd_copy + 9) && errno == 0 &&
                     counts >= ZERO_ENC_MIN && counts <= ZERO_ENC_MAX &&
                     (*end == '\0' || *end == '\r' || *end == '\n');
            if (ok)
            {
                __disable_irq();
                enc1_val = (int32_t)counts;      /* NOT 0: firmware x now equals host x */
                __enable_irq();
                Haptic_ResetMemory();             /* x_max / v / prev_x */
                /* optional ACK, same style as PONG: */
                /* snprintf(ack, sizeof ack, "ZERO_OK;%ld\n", counts); queue on UART DMA */
            }
            /* else: ignore silently (optionally "ZERO_ERR\n") */
        }
```

Notes:

1. Prefix match + `strtol`, same style as the `PING;` branch (`main.c:168`). The command is already NUL-terminated by the RX ISR (`main.c:74`).
2. RX buffer is `RX_BUFFER_SIZE = 64` (`main.c:33`); `ZERO_ENC;-1000000\n` is 18 bytes, so 64 B is enough; no buffer change needed. Longer lines are truncated by the ISR (`main.c:81`), which `strtol` range check rejects.
3. `Haptic_ResetMemory()` sets `prev_x_mm = 0` (`needle_haptic.c:130`). With `enc1_val != 0` the next `Haptic_Update` sees `x - prev_x_mm = x` and a one-sample velocity spike. Recommended companion change: in `Haptic_ResetMemory` (or a new `Haptic_SyncPosition(int32_t enc1)`), set `prev_x_mm = enc1 * ENC1_MM_PER_COUNT` and `haptic_state.x_mm` to the same value instead of 0.
4. `enc1_val` is `volatile int32_t` updated in the main loop by `Encoder_Update()` (`encoder.c:54`), not in an ISR, so the `__disable_irq()` is only a precaution.
5. Persistence: the value is lost on board reset (encoder restarts at 0). The host detects the reset from `ts` going backwards (MIGRATION_SPEC section 10 B) and raises `needs_rezero`; the user must Set Zero again (which resends `ZERO_ENC;`).
6. `enc2_val` / `enc3_val` (yaw/pitch) are not used by the firmware haptics, so they need no command; their zero is host-side only.

## Enabling

Flash the patched firmware, then start the backend with `FIRMWARE_ZERO_ENC=1` (there is no frontend flag: the server's `FIRMWARE_ZERO_ENC` decides the `command` in the Set Zero reply, and in Web Serial mode the browser simply writes that `command` to the port; `/encoder/state` exposes `firmware_zero_enc`, shown as a hint in Settings). With `ZERO_ENC` the reply's `offset` is the adjusted one and the browser uses it as is. Keep it `0` for stock firmware.

## Firmware constants must match hardware

`needle_haptic.h` `ENC1_CPR` must change from 1600 to **2400** (Linear encoder E38-S6-600, 600 PPR x4). Otherwise the firmware computes depth with 0.0373 mm/count instead of 0.0249 mm/count, i.e. 1.5x too deep, and the skin/pleura forces arrive early. The host (tissue_model.py LINEAR_CPR) and firmware must use the same value.
