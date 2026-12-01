# Aircraft test pack (all fictional)

A complete, made-up aircraft-parts bid to try Pioneer with. **Federal Logistics Agency** asks **Northfield Precision Works** to quote a main landing-gear bracket and three other parts for the **RX-9 trainer** flown by **Ridgeline Air Wing**. The depot needs a forging partner and inspection, so it runs two sealed sourcing events. Every name, part number, NSN and price is invented.

The files are in [`out/`](out). Some contain deliberate mistakes, so you can watch governance catch them.

## Load it in the browser

1. Start Pioneer (see the main README) and open http://localhost:8000.
2. **Admin → Packs & demo data**: enable **Defense and government** (adds NSN, CAGE and CLIN names).
3. **Configuration**: load the files **one at a time, in order**. For each one, set the classification and scope from the table, and leave *Review mappings in Mapping Studio* ticked to see how the columns are matched. If Mapping Studio chose a different entity from the *Read as* column (it can't tell labour rates from machine rates, or that a PDF table holds CLIN lines), pick the one in the table. Then publish.

| File | Read as | Classification | Scope | What should happen |
|---|---|---|---|---|
| `01_Customers_and_Suppliers.csv` | organisation | Public |  | 9 records |
| `02_Aircraft_RFQ_Queue.xlsx` | opportunity | Commercially confidential |  | 8 records, 1 in quarantine. OPP-AC-0418 has bid step 'Pending', not an allowed step: quarantined |
| `03_RFQ_FLA-26-Q-0412_Tender.csv` | tender | Commercially confidential | Opportunity `OPP-AC-0412` | 1 record |
| `04_RFQ_FLA-26-Q-0412_CLINs.csv` | tender_line | Commercially confidential | Opportunity `OPP-AC-0412` | 4 records |
| `05_RFQ_FLA-26-Q-0412_Letter.pdf` | tender_line | Commercially confidential | Opportunity `OPP-AC-0412` | 4 records, 4 in quarantine. The CLIN table is read from the PDF; the letter names no tender id, so the lines wait in quarantine (linking them is Phase 2 document intake) |
| `06_TDP_Requirements_LGB-7720.csv` | requirement | CUI | Opportunity `OPP-AC-0412` | 12 records. CUI: only users cleared for CUI and CUI-trained see them |
| `07_Drawing_Notes_LGB-7720_RevD.txt` | (found by Pioneer) | CUI | Opportunity `OPP-AC-0412` | 0 records. CUI drawing notes: kept in the restricted store, never sent to the AI |
| `08_Work_Cards_Aircraft.xlsx` | (found by Pioneer) | Internal |  | 23 records. 4 work cards, 19 operations; CNC op 20 is 0.5 h run with 2 operators (1.0 labour-hour per unit) |
| `09_Labour_and_Machine_Rates.json` | labor_rate | Commercially confidential |  | 6 records |
| `10_Stock_SAP_Export.xlsx` | (found by Pioneer) | Internal |  | 8 records. SAP column names (MATNR, LABST ...) |
| `11_Sourcing_Events.csv` | sourcing_event | Commercially confidential |  | 2 records |
| `12_Quote_Ironvale_Forgings_USD.csv` | supplier_bid_line | Commercially confidential | Sourcing event `SE-AC-051`, tick *Supplier responses* | 2 records. Prices sealed |
| `13_Quote_Kestrel_Forge_EUR.xlsx` | supplier_bid_line | Commercially confidential | Sourcing event `SE-AC-051`, tick *Supplier responses* | 2 records. Prices sealed |
| `14_Quote_ClearView_NDT_GBP.xlsx` | supplier_bid_line | Commercially confidential | Sourcing event `SE-AC-052`, tick *Supplier responses* | 1 record. Prices sealed |
| `15_Quote_with_a_mistake.csv` | supplier_bid_line | Commercially confidential | Sourcing event `SE-AC-052`, tick *Supplier responses* | 1 record, 1 in quarantine. Prices sealed. Negative price: quarantined; the reason is hidden until the opening |
| `16_Hangar_Canteen_Menu.csv` | (found by Pioneer) | Internal |  | 0 records, 3 rows blocked. Not bid data: blocked at Gate 1, kept in Bronze |

## What to look at afterwards

- **Data → Supplier bid line**: suppliers and quantities are shown, prices and lead times say *sealed*.
- **Governance → 06 Monitor loop**: the quarantine holds the RFQ-queue row with an unknown bid step, the four letter lines without a tender, and the negative quote (its reason hidden until the opening).
- **Governance → 02 Filter & dedup**: the canteen menu was blocked at Gate 1 and is kept in Bronze.
- **Governance → 07 Audit chain**: every load and decision, hash-chained and intact.
- **Governance → 08 AI calls**: with the AI switched on, the CUI drawing notes and requirements are refused, never sent.
- **Data → Supplier bid line → Open bids**: event `SE-AC-051`'s opening time has passed, so it can be opened (by the team's `opener` when sign-in is on); its prices then appear and the opening is in the audit log. `SE-AC-052` stays sealed until 15 January 2027.

Rebuild the files with `python samples/aircraft_pack/build_aircraft_pack.py`. `tests/test_aircraft_pack.py` loads them the same way and checks every expectation above.
