# Two flights and one aircraft worked by hand

Inputs are read from `fixtures/sample-day.json`.

## SND 214, Jeddah to Riyadh, 20:30 to 22:15, at 20:00

Forecast issued 18:00.

* Departure end, Jeddah 20:30: visibility 9.7 km, gusts 13 kt. Both parts are 0.
* Arrival end, Riyadh 22:15: visibility 0.8 km, gusts 34 kt.
  * V = (5 - 0.8) / 3.5 = 1.2, limited to 1
  * G = (34 - 15) / 20 = 0.95
* The arrival is the worse end. Score = 0.75 x 1 + 0.25 x 0.95 = 0.75 + 0.2375 = **0.9875, red**, shown as 0.99.

Rule 2.1 gives the same score: V is already at its limit.

## SND 118, Madinah to Riyadh, 00:25 to 02:01, at 21:00

Forecast issued 21:00.

* Departure end, 00:25 lies between two steps, so the step at 00:30 counts: visibility 9.7 km, gusts 13 kt. Both parts are 0.
* Arrival end, 02:01, so the step at 02:15 counts: visibility 3.7 km, gusts 25 kt.
  * G = (25 - 15) / 20 = 0.5

| | Rule 2.0 | Rule 2.1 |
|---|---|---|
| V | (5 - 3.7) / 3.5 = 0.3714 | (8 - 3.7) / 6.5 = 0.6615 |
| Score, 0.75 V + 0.25 G | 0.2786 + 0.125 = **0.4036, amber** | 0.4962 + 0.125 = **0.6212, red** |

## Aircraft 03, from 15:00 to 21:00

It starts at Dammam, flies SND 808 to Riyadh (15:30 to 16:36) and leaves again with SND 305 at 20:45. Observed dust index: 0.03 everywhere until the dust wall; at Riyadh 0.25 at 19:45 and 1.00 from 20:00 to 21:00.

| Part | Sum |
|---|---|
| Ground at Dammam: quarter hours ending 15:15 and 15:30 | 2 x 0.03 = 0.06 |
| Departure from Dammam at 15:30 | 2 x 0.03 = 0.06 |
| Arrival at Riyadh at 16:36, step 16:45 | 2 x 0.03 = 0.06 |
| Ground at Riyadh: whole quarter hours ending 17:00 to 19:30 | 11 x 0.03 = 0.33 |
| The quarter hour ending 19:45 | 0.25 |
| The four ending 20:00 to 20:45 | 4 x 1.00 = 4.00 |
| Departure from Riyadh at 20:45 | 2 x 1.00 = 2.00 |
| Cruise, 20:45 to 21:00 | 0 |

Together **6.76 sample dust units**. The sample limit is 10, so it is not over.
