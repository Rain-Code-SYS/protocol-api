# protocol_sdk

Small client for the Protocol Schema API (`ProtocolClient`).

- `get_schema(id)` fetches (and caches) a schema from `/protocols/{id}`.
- `parse_message(id, raw)` / `build_message(id, dict)` handle delimited text; `decode_bitfield` / `encode_bitfield` handle bitfield protocols.

## Delimited schemas with a `prefix` tag
A schema may carry an optional `"prefix"` (a tag that is not a field). `parse_message` requires the first token to equal the prefix, strips it, then needs exactly `len(fields)` values. `build_message` prepends it. Schemas without `prefix` behave as before (e.g. `trig_protocol_2` = `ts;enc1;enc2;enc3`, exactly 4 fields).

## Firmware (low-level, 2,000,000 baud) protocols
| id | wire format |
|----|-------------|
| `firmware_data` | `DATA;timestamp;enc1;enc2;enc3;force_mN;voltage_mV;dac_raw;duty_x10;pwm_raw` (10 tokens). Host scaling: force N = mN/1000, volts = mV/1000, duty % = x10/10 |
| `firmware_ping` | `PING;t_us` |
| `firmware_pong` | `PONG;sent_us;stm_tick_ms` |
| `firmware_reset_mem` | `RESET_MEM` |
| `firmware_zero_enc` | `ZERO_ENC;counts` (needs a firmware patch) |

`firmware_data` still yields `timestamp, enc1, enc2, enc3` under the same names as `trig_protocol_2`, so old consumers keep working. The wire values are raw integers; scaling is done by `encoder_reader.py`.
