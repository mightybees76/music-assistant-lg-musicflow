# Third-party notices

## LG MusicFlow (Legacy) for Home Assistant

This Music Assistant provider contains code adapted from **LG MusicFlow (Legacy) for
Home Assistant**, created and maintained by **sidprax**.

- Upstream repository: https://github.com/sidprax/ha-lg-musicflow
- Upstream author/maintainer: https://github.com/sidprax
- Upstream licence: MIT (full text below, and in `LICENSES/ha-lg-musicflow-MIT.txt`)

Adapted files, each marked with a file-level comment:

- `lg_musicflow/protocol.py`: the encrypted LG Music Flow controller framing (TCP 9741).
- `lg_musicflow/client.py`: connection handling, speaker commands, state requests and the
  `LOCAL_PLAY_URL` playback sequence.
- `lg_musicflow/stream.py`: the H5-compatible HTTP range server, including the Music
  Assistant Flow Mode workaround that serves the speaker's startup probes from `/single/`
  and the long-lived playback request from `/flow/`.

The Music Assistant provider wrapper (`provider.py`, `player.py`, `setup_flow.py`,
`identity.py`, `validation.py`), the tests and the documentation are separate work in this
repository, licensed under the Apache License 2.0 (`LICENSE`). The upstream project and its
author are not responsible for this Music Assistant port.

### Upstream licence text

```text
MIT License

Copyright (c) 2026

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
