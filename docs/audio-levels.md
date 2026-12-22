# Audio levels across the voice modes

The suites in `acceptance/audio` set a radio's levels so that speech is as easy to understand and as
loud in every mode. They run on any radio: its file lists the modes it has, and the ones it hasn't are
skipped.

| Suite | Question | Needs |
|---|---|---|
| `01__vocoder.robot` | What speech level does each vocoder understand best? | this computer only |
| `02__receive.robot` | Is every mode as loud as FM at the same volume, and unclipped? | a transmitter, the speaker line |

## The method

- **Transmit is set by the vocoder.** Recorded talkers go through each vocoder and back at levels from
  -56 to -4 dBFS, and STOI scores the result. -20 dBFS active speech suits every vocoder measured
  (Codec 2, AMBE+2, IMBE), so that is what a radio's mic chain should give its vocoder.
- **Receive is set by FM.** The level of received FM depends only on the deviation. The same sentences go
  out in FM, with the talker's peaks at 4.5 kHz deviation (25 kHz channel), and in each digital mode, at
  -20 dBFS into the vocoder. The level heard is the active speech level at the speaker line. The message
  of a failed test gives the gain that would level the mode.
- A recording counts as clipped when more than 1 in 10,000 samples is within 2 % of its highest.

## The radio's file

```yaml
voice:
  # rx and tx are each on unless said: {rx: true, tx: false} for receive only
  modes: {fm: , m17: , dmr: {tx: false}}
  # Volume settings for a radio whose console takes them (`vol a`); left out,
  # the operator sets the volume once
  volumes: {even: 69, loud: 127}
  rx_spread_db: 3     # how far a mode may be from FM
  rx_min_stoi: 0.7    # the least STOI at the speaker
```

## The bench's file

Vocoders with no package are commands; `{in}`, `{bits}` and `{out}` are files, speech is s16le at 8 kHz.
A mode whose vocoder is missing is skipped.

```yaml
vocoders:             # speech in, speech out, for 01__vocoder
  ambe2-2450: ["ambe2_ref enc {in} {bits}", "ambe2_ref dec {bits} {out}"]
vocoder_encoders:     # speech in, frames out, for 02__receive
  ambe2-2450: "ambe2_ref enc {in} {out}"    # 9 octets a frame, FEC included
  imbe-4400: "imbe_frames enc {in} {out}"   # 11 octets a frame, u_0 first
```

## Running them

```bash
uv run robot -A bench/<radio>.local.args -v "SPEECH:<folder>/*.wav" -v FIRMWARE:<sha> \
    -d runs/levels acceptance/audio
```

`SPEECH` is WAV recordings, one talker each, such as the Open Speech Repository's.

## Not covered yet

- Receive has no generator for D-STAR, NXDN, YSF or TETRA (`oat.voice_air`): those are skipped.
- Transmit levels from the microphone: no suite yet.
