# Example data of the R package mmrm

`fev_data.csv` is the data set `fev_data` of [mmrm](https://github.com/openpharma/mmrm), version 0.3.19.9000 (main branch, downloaded on 2026-12-27). The package calls it an artificial dataset: no real patients are in it.

- Copyright: the authors and copyright holders named in the package's [DESCRIPTION](https://github.com/openpharma/mmrm/blob/main/DESCRIPTION).
- Licence: Apache License 2.0, in the file `LICENSE` beside this one.
- Changed here: turned from `fev_data.rda` into CSV, with 6 of its 10 columns (`USUBJID`, `AVISIT`, `ARMCD`, `RACE`, `SEX`, `FEV1`). All 800 rows and their values are as they were.

`tests/test_visits.py` compares our mixed model with the results that the package publishes for these data.
