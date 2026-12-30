# Protocol

Reverse-engineered notes for the STM32F100 controller firmware and the
official Windows service application used by the Vents VUT 250 VB EC A14
ventilation unit.

The unit has two application-level serial links:

- USB/PC control via a CP210x USB-to-UART bridge.
- Front panel UART.

## Serial links

| Link | MCU peripheral | Pins | Settings | Purpose |
| --- | --- | --- | --- | --- |
| USB/PC | USART1, `0x40013800` | PA9 TX, PA10 RX | 38400 8N1 | Register read/write protocol used by the Windows app |
| Panel | USART2, `0x40004400` | PA2 TX, PA3 RX | 600 8N1 | One-byte panel command/status protocol |

The firmware configures both UARTs for 8 data bits, no parity, 1 stop bit, RX
and TX enabled. No hardware flow control was found.

No UART polarity inversion was found in the firmware. The panel link is
configured as a normal STM32 USART2 peripheral: PA2 is alternate-function
push-pull TX, PA3 is floating RX, and the USART is initialized at 600 baud.

## USB/PC register protocol

The PC protocol is byte-oriented. The official app sends bytes as separate USB
serial writes; a reimplementation should keep a small inter-byte delay such as
2 ms.

### Read register

Request:

```text
FF 01 rr
```

Response:

```text
hh ll
```

The response is a 16-bit big-endian value.

### Write register

Request:

```text
FF 00 rr hh ll
```

There is no response. The written value is a 16-bit big-endian value.

Unsupported reads return `0x0000`. Unsupported writes are ignored but still set
the firmware's internal dirty flag.

The write handler stores a value only for the registers marked R/W or W in the
map below; every other address is discarded. Command bytes other than `00` and
`01` are dropped. Written values are not range-checked: the firmware stores
whatever 16-bit value it receives (see [Value ranges](#value-ranges)).

### Register map

| Register | Canonical name | Access | Firmware default | Meaning |
| --- | --- | --- | ---: | --- |
| `0x10` | `inflow_standby_setpoint` | R/W | 0 | Inflow setpoint, panel mode 0 / standby |
| `0x11` | `inflow_speed_1_setpoint` | R/W | 400 | Inflow setpoint, panel mode 1 |
| `0x12` | `inflow_speed_2_setpoint` | R/W | 700 | Inflow setpoint, panel mode 2 |
| `0x13` | `inflow_speed_3_setpoint` | R/W | 1000 | Inflow setpoint, panel mode 3 |
| `0x14` | `inflow_force_input_setpoint` | R/W | 1000 | Inflow force-input setpoint |
| `0x15` | `inflow_humidity_boost_setpoint` | R/W | 1000 | Inflow humidity-boost minimum setpoint |
| `0x20` | `outflow_standby_setpoint` | R/W | 0 | Outflow setpoint, panel mode 0 / standby |
| `0x21` | `outflow_speed_1_setpoint` | R/W | 400 | Outflow setpoint, panel mode 1 |
| `0x22` | `outflow_speed_2_setpoint` | R/W | 700 | Outflow setpoint, panel mode 2 |
| `0x23` | `outflow_speed_3_setpoint` | R/W | 1000 | Outflow setpoint, panel mode 3 |
| `0x24` | `outflow_force_input_setpoint` | R/W | 1000 | Outflow force-input setpoint |
| `0x25` | `outflow_humidity_boost_setpoint` | R/W | 1000 | Outflow humidity-boost minimum setpoint |
| `0x30` | `bypass` | R/W | 0 | Current bypass state/readback; USB writes do not actuate the damper |
| `0x31` | `bypass_hardware_present` | R/W | 1 | Bypass hardware present; when 0, opening the bypass stops the inflow fan instead |
| `0x32` | `bypass_polarity_invert` | R/W | 1 | Bypass polarity/invert |
| `0x40` | `inflow_rpm` | R | runtime | Inflow fan tachometer value; display RPM = raw * 60 / PPR |
| `0x41` | `outflow_rpm` | R | runtime | Outflow fan tachometer value; display RPM = raw * 60 / PPR |
| `0x50` | `humidity_sensor_input` | R | runtime | 0-10 V humidity sensor input; displayed as both voltage and humidity level |
| `0x51` | `temperature` | R | runtime | Temperature value, stored as °C + 40 |
| `0x52` | `force_input_state` | R | runtime | Force input indicator / derived force state |
| `0x53` | `filter_runtime` | R | runtime | Filter runtime counter, `hours = raw / 6` |
| `0x54` | `filter_replacement_reset` | W | n/a | Filter replacement reset command: clears `0x53` |
| `0x55` | `filter_replacement_interval` | R/W | 52560 | Filter replacement interval, `hours = raw / 6`; app range 1-9999 hours |
| `0x60` | `commit_config_to_flash` | R | n/a | Special command: commits config to flash, returns `0xFFFF` |
| `0x70` | `freeze_protection_threshold` | R/W | 3 | Freeze/frost protection threshold, °C; app range 1-31 °C |
| `0x72` | `humidity_boost_threshold` | R/W | 60 | Humidity boost threshold, percent RH; app range 30-80 |
| `0x80` | `unused_80` | R/W | 3540 | Persisted register; no firmware consumer found |
| `0x81` | `unused_81` | R/W | 3540 | Persisted register; no firmware consumer found |
| `0x82` | `unused_82` | R/W | 150 | Persisted register; no firmware consumer found |
| `0x83` | `unused_83` | R/W | 20 | Persisted register; reloads an internal countdown that nothing reads, so it has no effect on the outputs |
| `0x90` | `fan_output_override` | W | volatile 0 | Fan-output override/test flag: nonzero forces both fans to full; write `0` to ensure normal operation |
| `0xFF` | `firmware_version` | R/W | `0x0204` | Firmware/config version; also marks the flash config block as valid |

### Firmware defaults

The table above lists the compiled fallback defaults. On startup, the firmware
initializes RAM with those fallback values, then checks the flash config block.
If the block is valid, saved values replace the fallbacks. If the block is
blank, the firmware saves the fallback values to flash.

For an already-configured unit, values read over USB can differ from these
defaults because the saved flash config overrides them.

### Speed setpoints

Fan setpoints use a 0-1000 scale:

```text
0    = 0%
400  = 40%
700  = 70%
1000 = 100%
```

The active normal ventilation mode is selected by the panel byte, not by a USB
register. The firmware selects setpoints as follows:

| Panel mode | Inflow register | Outflow register |
| ---: | --- | --- |
| 0 | `0x10` | `0x20` |
| 1 | `0x11` | `0x21` |
| 2 | `0x12` | `0x22` |
| 3 | `0x13` | `0x23` |

The selected setpoints are then adjusted, in modes 1-3 only:

- Humidity boost raises each fan to at least its humidity-boost setpoint (see
  [Humidity boost](#humidity-boost)).
- Freeze protection can force the inflow fan to 0 (see
  [Freeze protection](#freeze-protection)).
- A temperature reading of 50 °C or more (`0x51` raw value 90 or more) forces
  both fans to 0.
- The force input, while active, replaces both results with the force-input
  setpoints `0x14` and `0x24`. This comes last, so it also overrides freeze
  protection and the temperature cut-out. Register `0x52` reads 1 while it is
  active.

Mode 0 uses `0x10` and `0x20` as they are: none of the adjustments above apply
to it, including freeze protection.

### Fan outputs

Each setpoint is written unchanged to a PWM compare register: inflow on TIM2
channel 2 (PA1), outflow on TIM3 channel 1 (PA6). Both timers count to 1000 and
are configured once at startup from constants. No register changes their
prescaler or period, so the PWM frequency cannot be changed over either serial
link; only the duty cycle follows the setpoints. A setpoint above 1000 gives a
constantly active output.

PA15 is driven high while either fan setpoint is nonzero and low when both are
zero.

### Control tick

A periodic timer interrupt (TIM6) drives the slow logic: tachometer averaging,
the filter runtime counter, the status bits, and the countdowns described under
[Saving configuration](#saving-configuration). It runs once a second. That is
what the official app's conversions assume (tachometer value × 60 for RPM, six
filter units per hour), and it was confirmed on a unit: the filter runtime
advances one hour per hour of running.

The tick is derived from the MCU clock, and the firmware would switch to a
three times faster clock if an external crystal started at boot. A unit whose
filter counter runs at three times the expected rate is in that case.

### Value ranges

The firmware does not validate written values, so a client has to. Values
outside the official app's ranges change fan behavior:

| Register | Effect of out-of-range values |
| --- | --- |
| Setpoints `0x10`-`0x25` | Above 1000: output constantly active |
| `0x10`, `0x20` | Nonzero: fans run in mode 0 with no protection logic |
| `0x70` | Compared as an unsigned value. Anything above the current temperature, including an intended negative such as `0xFFFF`, keeps the inflow fan off |
| `0x72` | Below the current humidity reading: boost stays on. 0-3: boost can never switch off once on |
| `0x55` | 0: the filter-due bit is always set |
| `0x90` | Nonzero: both fans forced to full, see [Saving configuration](#saving-configuration) |
| `0xFF` | `0xFFFF` followed by a commit: factory reset on the next boot |

### Freeze protection

Register `0x70` sets the freeze protection threshold, which acts on the inflow
(supply) fan. The firmware decodes the temperature register `0x51` to °C
(raw − 40) and compares it against the threshold:

- Temperature ≤ threshold: the inflow fan output is forced to 0 and a "freeze
  active" flag is latched.
- The fan stays off until temperature reaches threshold + 3 °C (a fixed 3 °C
  recovery hysteresis), then normal setpoint control resumes.

### Bypass registers

Register `0x30` exposes the current bypass state and can be written through the
USB register handler, but that write only changes the register backing value. It
does not call the damper open/close routines and does not actuate the physical
bypass damper.

The firmware calls the damper open/close routines from the panel command logic
when panel bit 3 changes. That path then updates the `0x30` backing value.

For bypass control, drive panel command bit `0x08`. Use register `0x30` as
state/readback only.

Registers `0x31` and `0x32` are configuration values:

- `0x31`: bypass hardware present/enabled. When it is 0 the damper output (PA14)
  stays low, and an open bypass command instead forces the inflow fan to 0 in
  modes 1-3, for units without a damper.
- `0x32`: bypass polarity/invert. It selects whether the damper output is high
  or low while the bypass is closed.

### Filter runtime counter

The firmware treats `0x53` and `0x55` as raw counters. It does not count down,
and it does not convert the values to hours internally. The official Windows app
displays/edits these values as hours using:

```text
filter_hours = raw / 6
filter_raw = filter_hours * 6
```

The Windows app confirms the write-side filter conversion by parsing the filter
hours field and multiplying it by `6` before storing the raw value. Its accepted
UI range is `1-9999` hours, corresponding to raw values `6-59994`; out-of-range
high input is clamped to `59994`.

The firmware adds one raw unit every 600 control ticks while a fan is turning.
At one tick a second that is 10 minutes, matching the app conversion of six raw
units per hour (see [Control tick](#control-tick)). Any display as hours/months
is consumer-side interpretation; the firmware register logic compares raw
values.

### Filter runtime counter rollover

`0x53` is a 16-bit counter and the firmware increments it without any upper
bound — it is not clamped at the interval or at any maximum. "Service due" is a
plain unsigned comparison, `filter_runtime >= filter_replacement_interval`. So
if the filter counter is left running past the interval and is never reset
(no `0x54` command and no panel service-reset), it keeps climbing until it wraps
`0xFFFF → 0x0000`. After the wrap `filter_runtime` is again below the interval,
so the service-due status bit (reported as bit 0 of the panel status byte)
**clears itself with no reset ever issued**, and the count restarts from zero.

Counting only advances while a fan is turning, so the horizon is in fan-runtime,
not wall-clock. At six raw units per hour the counter wraps at `65536 / 6 ≈
10923` hours of runtime. With the default interval of `52560` (8760 h) the
warning therefore appears at 8760 h and then silently disappears roughly
`(65536 − 52560) / 6 ≈ 2163` hours (~90 days) of further runtime later; a larger
interval shortens that window. Consumers that surface the filter-due state
should latch it on their own rather than trusting it to persist until serviced.

### Tachometer calculation

Registers `0x40` and `0x41` expose averaged pulse counters. The firmware does
not divide by pulses-per-revolution. The Windows app's "resolution/PPR" setting
appears to be client-side display scaling.

For PPR = 1:

```text
RPM = tach_value * 60
```

For another PPR value:

```text
RPM = tach_value * 60 / PPR
```

### Humidity input calculation

Register `0x50` is the humidity sensor input value. The official app uses it
for both the humidity readout and the manual's "Voltage: current voltage level
at the 0-10 V input" diagnostic readout.

The official Windows app displays this value as:

```text
voltage_V = raw_0x50 / 333.0
```

The app also derives the displayed humidity percentage from the same raw value:

```text
humidity_percent = raw_0x50 / 33
```

This is effectively the common 0-10 V sensor convention:

```text
0 V  ~= 0% RH
10 V ~= 100% RH
humidity_percent ~= voltage_V * 10
```

The formulas are not exactly identical because the Windows app uses integer
divisors `333` and `33` directly.

### Humidity boost

The firmware humidity-boost decision uses the same ADC-derived signal as
register `0x50` and the threshold in register `0x72`. Internally it compares
`raw_0x50 / 3` against `reg_0x72 * 11`, which is equivalent to comparing
`raw_0x50 / 33` against the threshold percentage.

```text
boost_on  when raw_0x50 / 3 >  reg_0x72 * 11
boost_off when raw_0x50 / 3 <= (reg_0x72 - 4) * 11
```

When humidity boost is active, the selected fan setpoints are raised to at
least the humidity-boost setpoints. These registers are setpoints used while
boost is active; they are not ventilation modes:

| Fan | Humidity-boost setpoint |
| --- | --- |
| Inflow | `0x15` |
| Outflow | `0x25` |

### Temperature

Register `0x51` exposes the firmware's temperature value. The value is stored
with a `+40` offset:

```text
temperature_C = reg_0x51 - 40
```

For example, a register value of `53` means:

```text
temperature_C = 53 - 40 = 13 °C
```

The `+40` offset is only a signed temperature encoding.

### Registers 0x80-0x83

Registers `0x80`, `0x81`, and `0x82` are exposed by the USB register
read/write handler and are included in the flash-persisted configuration block,
but no firmware logic was found that reads their backing RAM variables.

Register `0x83` is read by the fan output update function: when either computed
fan setpoint changes, the firmware reloads an internal countdown from `0x83`,
and the control tick decrements it. Nothing tests that countdown. The new
setpoint is written to the PWM output immediately, so `0x83` has no effect on
the outputs either.

### Saving configuration

Writes update RAM only. To persist configuration, read register `0x60`. The
firmware erases the config block, rewrites it from RAM, and returns `0xFFFF`.

The persisted block holds `0xFF`, the setpoints `0x10`-`0x15` and `0x20`-`0x25`,
`0x30`-`0x32`, the filter runtime counter `0x53`, `0x55`, `0x70`, `0x72`, and
`0x80`-`0x83`. Every persisted value can be read back through its register, so a
full read shows the complete saved state.

Uncommitted writes do not simply stay in RAM:

- **Revert.** Any write, including an ignored one, sets a dirty flag. Once the
  USB link has been quiet for about 16 seconds (16 control ticks), the firmware
  reloads the whole config block from flash and clears the flag. Every received
  byte restarts that count, so a client that keeps polling holds uncommitted
  values in RAM indefinitely. The reload also returns the filter runtime counter
  to its last saved value.
- **Automatic save.** The firmware rewrites the config block by itself, to keep
  the filter runtime counter, every three hours of fan runtime (10800 control
  ticks), and when the panel resets the filter timer. This saves whatever is in
  RAM at that moment, uncommitted writes included.

So commit a write right away, or expect it to be either reverted or saved at a
time the client does not choose.

A reset of the controller discards RAM and reloads the saved block.

### Factory reset

There is no dedicated command, but the first word of the config block, which
`0xFF` reads and writes, doubles as its validity marker. At boot a marker of
`0xFFFF` means "blank": the firmware then saves its compiled defaults over the
block. Writing `0xFFFF` to `0xFF` and committing therefore restores the firmware
defaults on the next boot, including a filter runtime counter of 0. An interrupted
config save that leaves the block erased has the same effect.

### Fan output override

`0x90` is write-only and is not saved to flash; a reset clears it.

- `0x90 == 0`: normal computed fan outputs.
- `0x90 != 0`: both PWM outputs are forced to 1000 (full), regardless of mode,
  freeze protection, and the temperature cut-out. The config reload described
  above does not clear it.

The Windows app writes `0x90 = 0` continuously. A reimplementation can safely
skip the heartbeat if it never writes `0x90` nonzero; writing `0x90 = 0` once on
connect is a reasonable defensive cleanup.

## Entering the application

The application protocol is available after the MCU boots from flash. On this
unit, CP210x control lines are wired so that:

| pyserial state | MCU pin state | Meaning |
| --- | --- | --- |
| `rts = True` | `BOOT0` high | Select STM32 system bootloader on reset release |
| `rts = False` | `BOOT0` low | Select user flash/application on reset release |
| `dtr = True` | `NRST` low | Reset asserted; MCU is held in reset |
| `dtr = False` | `NRST` released/high | Reset released; MCU runs/boots |

A minimal connection sequence is:

1. Open the serial port at `38400 8N1`.
2. Set `RTS = false` so `BOOT0` is low.
3. Pulse reset with `DTR = true` (`NRST` low), wait about `400 ms`, then
   `DTR = false` (`NRST` released/high).
4. Wait about `800 ms` for the application to boot.
5. Poll register `0xFF` with `FF 01 FF`; a two-byte response confirms the
   application protocol is active.

No STM32 bootloader command is required to enter the application when BOOT0 is
low.

## Panel protocol

The panel link is a separate 600 baud UART protocol. It is not the USB register
protocol.

The firmware receives one byte from the panel, debounces it, interprets it as a
bitfield, and sends one status byte back.

### Panel command byte

| Bits | Mask | Meaning |
| --- | --- | --- |
| 0-1 | `0x03` | Active ventilation mode: 0, 1, 2, or 3 |
| 2 | `0x04` | Service/filter timer reset request, acted on only when service is due |
| 3 | `0x08` | Bypass command: 0 = closed/normal, 1 = open |
| 4-7 | `0xF0` | No application use found |

Common command bytes:

| Byte | Meaning |
| ---: | --- |
| `0x00` | Mode 0, bypass closed |
| `0x01` | Mode 1, bypass closed |
| `0x02` | Mode 2, bypass closed |
| `0x03` | Mode 3, bypass closed |
| `0x08` | Mode 0, bypass open |
| `0x09` | Mode 1, bypass open |
| `0x0A` | Mode 2, bypass open |
| `0x0B` | Mode 3, bypass open |
| `0x04`..`0x07` | Same modes, plus service reset request |
| `0x0C`..`0x0F` | Same modes with bypass open, plus service reset request |

### Command repeat cadence

The firmware debounces panel command changes with a stability counter. When the
received byte matches the currently accepted command, the counter increments up
to 10. When a different byte arrives while the counter is nonzero, the counter
is decremented and the old accepted command is still used. The new command is
accepted only after enough repeated different bytes have counted the stability
down to zero; the firmware then stores the new byte and reloads the counter to
10.

This means a replacement panel or bridge should repeat the current command byte
continuously, not only send it once on change. A 1 second cadence can make mode
or bypass changes take roughly 10 seconds to apply. Repeating every 100 ms gives
about a 1 second worst-case command-change latency while leaving ample margin on
the 600 baud UART.

### Panel silence

The fan and bypass outputs are recomputed only when a panel byte is received.
If the panel (or a bridge standing in for it) stops sending, the outputs keep
their last values: the fans hold their speed and the bypass its position. The
firmware counts ticks without a panel byte and raises the alarm bit after 30,
but it does not stop the fans.

### Panel status byte

The firmware sends:

```text
status = status_bit_1 | status_bit_0
```

Observed meanings:

| Bit | Mask | Meaning |
| --- | --- | --- |
| 0 | `0x01` | Service/filter timer due |
| 1 | `0x02` | Blinking/alarm indicator, toggled for sensor/communication/fan-health conditions |

Bit 1 toggles on every control tick while any of these holds: temperature
reading of 50 °C or more, no panel byte for 30 ticks, or a fan that is commanded
to run but shows fewer than 2 tachometer pulses per tick (checked every 20
ticks). The fan-health condition only raises this bit; it does not stop a fan.
