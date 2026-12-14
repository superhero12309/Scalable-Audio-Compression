# Public audio sources

Prepared audio is not committed. `public_full_manifest.csv` records URLs,
checksums, category, rights and the transformations applied to every file.

- FSDD, Zohar Jackson and contributors:
  https://github.com/Jakobovski/free-spoken-digit-dataset
  CC BY-SA 4.0: https://creativecommons.org/licenses/by-sa/4.0/
  Source revision: 26eb9aaf76e81b692f806f9140c2d2777410d7a1.
  Selected utterances: digits 0–9, Jackson, index 0.
- ESC-50 / ESC-10, Karol J. Piczak and original Freesound creators:
  https://github.com/karolpiczak/ESC-50
  Only ESC-10-tagged files are selected (CC BY 3.0). The original attribution
  notice is retained in `ESC-50-LICENSE.txt`, including per-recording credits.
  Source revision: 33c8ce9eb2cf0b1c2f8bcf322eb349b6be34dbb6.
- University of Iowa Musical Instrument Samples, Lawrence Fritts:
  https://theremin.music.uiowa.edu/mis.html
  Piano recordings: https://theremin.music.uiowa.edu/MISpiano.html
  Source explicitly permits use in projects without restrictions; no specific
  Creative Commons or SPDX license is asserted. Ten forte piano notes
  C4,D4,E4,F4,G4,A4,B4,C5,D5,E5 are used, not complete songs.

Preparation converts to mono using channel averaging, linearly interpolates
to 44.1 kHz, repeats/crops to 10–19 seconds and creates one shifted-channel
stereo fixture per category. These are derivatives. Preserve attribution and
the respective source terms when redistributing them. Speech derivatives
retain CC BY-SA 4.0. Environment derivatives retain CC BY 3.0.

Synthetic fixtures are generated analytically with seed 232. The project
author dedicates those generated signals to CC0-1.0:
https://creativecommons.org/publicdomain/zero/1.0/
They are smoke/performance fixtures, not real speech, music or field recordings.
