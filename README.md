# HERO: Human Experience in Regulated Offices

HERO is a laboratory study of office work in a moderately warm and a warm room. Twenty-four people each took part in two
sessions in a climate chamber of the University of Perugia, in August and September 2024. They read, typed, discussed and
made a call while brain activity, skin conductance, skin temperature, room climate and repeated comfort ratings were
recorded.

The study belongs to the MuSIC doctoral network
([project DC1](https://music-dn.com/individual-research-projects-wp2/#:~:text=DC1.%20Steady%2Dstate%20neurological%20reaction%20and%20perception)).
This repository describes the study and holds the code that prepared the published dataset. The data are on Zenodo.

| | |
|---|---|
| Dataset | [10.5281/zenodo.17957768](https://doi.org/10.5281/zenodo.17957768), open, CC BY 4.0 |
| Data paper | Data in Brief 66, 112822 (2026), [10.1016/j.dib.2026.112822](https://doi.org/10.1016/j.dib.2026.112822) |
| Protocol | [10.17504/protocols.io.6qpvryx72gmk/v1](https://doi.org/10.17504/protocols.io.6qpvryx72gmk/v1) |

![Study overview](metadata/figures/HERO_Overview.png)

## Study design

**Participants.** 24 healthy adults, coded `P01`–`P20`, `P22` and `P24`–`P26`.

**Conditions.** Each participant has one session per condition, 2 to 29 days apart. `P01_LT` is the lower-temperature
session of participant P01.

| Condition | Target | Measured air temperature: mean of the sessions (range) |
|---|---|---|
| `LT`, lower temperature | 22–24 °C | 24.6 °C (22.7–26.7) |
| `HT`, higher temperature | 30–32 °C | 31.7 °C (30.5–32.8) |

**Order.** 23 of the 24 participants had the `LT` session first; only P13 started with `HT`. A difference between the
conditions can therefore also reflect a difference between the first and the second visit.

**Phases.** Every session has the same nine phases: baseline, reading, washout 1, typing, washout 2, discussion,
washout 3, call, washout 4. Their start and end are in `timeline.csv`. The baseline is the 5 minutes before the reading
task and the last washout the 3 minutes after the call. The other washouts are the pauses between two tasks, usually 3
minutes long (1 to 23).

## What was recorded

| Folder | Measure | Device | Time resolution in the dataset |
|---|---|---|---|
| `eeg/` | EEG at TP9, AF7, AF8 and TP10 (µV) | Muse headband | 256 Hz |
| `eda/` | Skin conductance (µS) | EmotiBit | 15 Hz grid, see below |
| `st/` | Skin temperature (°C) | EmotiBit | 7.5 Hz grid, see below |
| `env/` | Air, globe and radiant temperatures, humidity, air speed | chamber sensors | one value every 30 s |
| `survey/` | Thermal, visual, acoustic and air-quality ratings, perceived productivity | questionnaire | 228 answers in 48 sessions |
| `vid/` | Numbers derived from webcam video: motion, brightness, sharpness, face present or not | laptop webcam | one row per video |

The videos themselves are not published.

## Before you use the data

These notes apply to the current version, 10.5281/zenodo.17957768.

- **Skin conductance and skin temperature are interpolated.** The exported logs hold on average 0.4 to 5.3 values per
  second, depending on the session (median 1.9). The preparation code placed them on regular 15 Hz and 7.5 Hz grids by linear interpolation.
  Use them for slow changes, such as means per phase, and not for single skin conductance responses.
- **Room data of P12_HT and P13_HT are in `env/LT_env.csv`.** Select room data by time and not by file name.
- **There are no room data for P06_HT, P07_LT, P08_LT and P15_HT.**
- **Missing recordings:** EEG of P24_LT; skin conductance and skin temperature of P10_HT.
- **`env/` gives time as Unix seconds in UTC.** The other folders use ISO 8601.
- **`vid/` also lists P23,** who has no data in the other folders.

## Code

[`code/prepare_dataset/`](code/prepare_dataset) holds the scripts that turned the recordings into the dataset. The
recordings are not public, so the scripts document what was done rather than let you repeat it.

| Script | Step |
|---|---|
| `built_timeline.py` | start and end of the nine phases of each session |
| `eeg_raw_by_timeline.py` | cuts the EEG to the phases and adds the phase labels |
| `emotibit_raw_mapping.py` | puts the EmotiBit signals on regular time grids |
| `emotibit_eda_st_by_timeline.py` | cuts skin conductance and skin temperature to the phases and adds the labels |
| `vid_manifest.py`, `vid_features_extract.py`, `vid_audit_release_pack.py` | video properties, derived numbers and quality table |

```bash
pip install -r requirements.txt
cd code/prepare_dataset
python built_timeline.py --schedule datetime_iso8601.csv --out timeline.csv
python eeg_raw_by_timeline.py --timeline timeline.csv --raw-dir raw/eeg --out-dir processed/eeg
python emotibit_raw_mapping.py raw/emotibit processed/emotibit
python emotibit_eda_st_by_timeline.py --timeline timeline.csv --raw-root processed/emotibit --out-root processed/emotibit_phases
```

The video scripts also need `ffmpeg`.

[`metadata/`](metadata) holds the perception questionnaire and the texts of the two task sets.

## Publications

- Data paper: Data in Brief 66, 112822 (2026). [10.1016/j.dib.2026.112822](https://doi.org/10.1016/j.dib.2026.112822)
- Building and Environment 292, 114256 (2026).
  [10.1016/j.buildenv.2026.114256](https://doi.org/10.1016/j.buildenv.2026.114256)

## Citation

If you use the data, please cite the dataset and the data paper. The dataset reference is in
[`CITATION.cff`](CITATION.cff).

The dataset is available under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
