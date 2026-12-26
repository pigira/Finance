# The Taxable gain is computed beside FIFO, never instead of it

A French Tax report needs gains at the weighted average acquisition price (PMP), while the Realized P/L follows FIFO (ADR 0001). We compute the Taxable gain separately, from the same Lots and Sales, only for the Tax report, and leave the Realized P/L and the dashboard as they are. The two figures will differ for the same Sale, and that is expected: the report has to say so where it shows the Taxable gain.

## Considered options

- **Replace FIFO with PMP everywhere.** One figure instead of two, but the P/L per Lot and the FX split at the purchase date would lose their meaning, every Realized P/L already shown would change, and the Dutch rules use neither method.
- **Use the FIFO figure in the report.** No new computation, but the amount to declare would be wrong as soon as an Asset was bought at two prices.

## Consequences

- Like the FIFO allocation, the Taxable gain is derived on every read, never stored.
- Tax rules live per Tax country and per year, with their source. A year without rules has no report: the rules of another year are never applied to it.
