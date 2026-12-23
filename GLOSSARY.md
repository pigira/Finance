# Pécule

A single-user portfolio tracker: what you own, what it cost, what it is worth today, and what you have already realized by selling, all in EUR.

## Language

**Asset**:
A security as listed on one exchange, identified by its ISIN and exchange together. The same ISIN on two exchanges is two Assets.
_Avoid_: Security, instrument, ticker

**Envelope**:
A named tax wrapper of one Envelope type, opened at one broker, that holds Lots and Sales. Called "Compte" in the interface.
_Avoid_: Account, wrapper, broker

**Envelope type**:
The legal kind of an Envelope (PEA, PEA-PME, CTO, Assurance-vie, PER, …). It suggests default cost properties; the Envelope's own values are the ones that count.
_Avoid_: Account type, regime

**Lot**:
One purchase of an Asset inside one Envelope, with an original quantity and a remaining quantity. A Lot is always a purchase; a sale is never a Lot.
_Avoid_: Transaction, buy order, line

**Sale**:
A disposal of part or all of an Asset's quantity held in one Envelope. It consumes remaining quantity from that Asset's Lots in the same Envelope, oldest purchase first (FIFO); it never touches Lots in another Envelope. It can never exceed the Position's Open quantity at its own date. On the same day, purchases count before sales.
_Avoid_: Sell transaction, exit

**Position**:
The open holding of one Asset in one Envelope: the sum of the remaining quantities of its Lots there. FIFO, Sale limits and Exit cost all work at this level.
_Avoid_: Holding, line, row

**Open quantity**:
What a Position holds at a given date: its purchases up to that date minus its Sales up to that date. Today it is the sum of its Lots' remaining quantities.
_Avoid_: Available quantity, balance

**Consolidated position**:
One Asset summed over every Envelope that holds it: the sum of its open Positions.
_Avoid_: Total position, aggregate, holding

**Closed position**:
A Position whose Lots are all fully sold. It leaves the dashboard but keeps its Lots and Sales, so its Realized P/L stays visible. An Asset leaves the dashboard only when all its Positions are closed.
_Avoid_: Archived asset, deleted position

**Realized P/L**:
The gain or loss locked in by Sales, counting fees on both the purchase and the sale. The purchase fees of a partly sold Lot, and the fees of a Sale that spans several Lots, are shared in proportion to quantity. It follows FIFO, so it is a performance figure, not the taxable gain.
_Avoid_: Realized gain, profit taken

**Unrealized P/L**:
The gain or loss on open Positions at today's price, counting purchase fees. Dividends are not included.
_Avoid_: Latent gain, paper gain

**Invested**:
The cost of the open quantity of all Positions, purchase fees included, at the FX rates of purchase. Sold quantities are not part of it.
_Avoid_: Total invested, capital

**Total performance**:
Unrealized P/L plus Realized P/L, as a percentage of everything ever bought: the cost of all Lots, sold quantities included. Dividends are not included.
_Avoid_: Overall return, total return

## Estimated costs

Estimates shown beside the P/L, never subtracted from it, always at today's values.

**Ongoing charges**:
The yearly fee an Asset itself charges (an ETF's or fund's TER), as a percentage of value. It belongs to the Asset, whatever Envelope holds it.
_Avoid_: TER (in prose), management fee

**Annual cost**:
What holding a Position costs per year at today's value: the Envelope's recurring fees (its fixed yearly fee shared by market value) plus the Asset's Ongoing charges.
_Avoid_: Running cost, yearly fees

**Latent exit tax**:
The tax that would be due if the Envelope were emptied today, from its rates and its age, on the gain of its open Positions only. It ignores personal allowances, which overstates it, and the gains already realized by Sales, which understates it for Envelopes taxed only at exit (PEA, assurance-vie).
_Avoid_: Deferred tax, tax liability

**Exit cost**:
What selling a Position today would cost: the estimated order fee plus its share of the Envelope's Latent exit tax, in proportion to its gain among the Positions with a gain.
_Avoid_: Exit fees, liquidation cost
