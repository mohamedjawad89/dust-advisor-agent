# Two flights scored by hand

Replay time 11:00, forecast issued 09:00. Inputs are read from `fixtures/sample-day.json`.

## SND 214, Jeddah to Riyadh, 11:30 to 13:15, rule 1.0

* Departure, Jeddah 11:30: visibility 10.0 km, gusts 14 kt. Both parts are 0.
* Arrival, Riyadh 13:15: visibility 1.3 km, gusts 34 kt.
  * V = (5 - 1.3) / 3.5 = 1.057, limited to 1
  * G = (34 - 15) / 20 = 0.95
  * end score = 0.75 x 1 + 0.25 x 0.95 = 0.9875
* The arrival is the worse end. Highest dust index on the track: 0.91.
* Score = 0.9 x 0.9875 + 0.1 x 0.91 = 0.88875 + 0.091 = **0.97975, red**, shown as 0.98.
* Parts: visibility 0.675, gusts 0.21375, route dust 0.091.

Rule 1.1 gives the same score: V is already at its limit.

## SND 118, Madinah to Riyadh, 13:00 to 14:36

* Departure, Madinah 13:00: visibility 10.0 km, gusts 14 kt. Both parts are 0.
* Arrival 14:36 lies between two steps, so the step at 14:45 counts: visibility 3.9 km, gusts 28 kt.
  * G = (28 - 15) / 20 = 0.65
* Highest dust index on the track: 0.65.

| | Rule 1.0 | Rule 1.1 |
|---|---|---|
| V | (5 - 3.9) / 3.5 = 0.3143 | (8 - 3.9) / 6.5 = 0.6308 |
| End score, 0.75 V + 0.25 G | 0.2357 + 0.1625 = 0.3982 | 0.4731 + 0.1625 = 0.6356 |
| Score, 0.9 x end + 0.1 x 0.65 | 0.3584 + 0.065 = **0.4234, amber** | 0.5720 + 0.065 = **0.6370, red** |
