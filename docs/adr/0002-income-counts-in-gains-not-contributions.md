# Income counts in the gains, never in the Net contributions

Until now Total gain was exactly the current value minus the Net contributions, and the chart read it as the gap between its two lines. Income breaks that equality, because a dividend paid in cash leaves the value of the holdings while cash itself is not tracked. We add Income to Total gain, Total performance, the Period gain and the Period performance, and leave the Net contributions alone:

    Total gain = value - Net contributions + Income that was not reinvested
               = Unrealized P/L + Realized P/L + Income

A Reinvested dividend is already in the value, through its DRIP Lot. That Lot is therefore left out of the Net contributions, and its Income is not added a second time in the first form. Only a Lot linked to a recorded Income is left out: a DRIP Lot typed by hand, without its Income, keeps counting as capital, so existing figures do not move until something is imported.

## Considered options

- **Lower the Net contributions by the Income received**, as if a dividend were a withdrawal. The gap between the two lines would remain the gain, but "Versements" would no longer say what was put in, and would fall without anything being sold.
- **Count Income in Total gain only.** It would no longer match the Period gain since the first purchase, nor the last point of the chart.

## Consequences

- The gap between the lines of the chart is no longer the whole gain: the tooltip states the Income part.
- A cash dividend used to buy shares again adds to the Net contributions like any purchase, since the app cannot know where the money came from. Total gain stays right.
- Income without an Asset (interest) counts for its Envelope but for no Asset, so the gains of the Assets no longer add up to the gain of their Envelope. The key figure states that part.
