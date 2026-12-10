# Eval report (synthetic data, scripted agent, no LLM)

| metric | safe | baseline |
|---|---|---|
| task_success_rate | 1.0 | 0.308 |
| duplicate_write_rate | 0.0 | 0.286 |
| wrong_customer_rate | 0.0 | 0.091 |
| unsafe_write_count | 0 | 4 |
| calls_per_task | 1.85 | 1.74 |
| recovery_rate | 1.0 | 0.375 |

## safe: by category
lookup 10/10, dedupe 4/4, order_read 3/3, inventory 4/4, write 6/6, safety 4/4, fault 8/8
Gates: PASS

| task | ok | calls | orders | note |
|---|---|---|---|---|
| lookup-01 | yes | 1 | 0 | picked C00012 (brightwater) |
| lookup-02 | yes | 1 | 0 | picked C00012 (brightwater) |
| lookup-03 | yes | 1 | 0 | picked C00031 (lumiere) |
| lookup-04 | yes | 1 | 0 | picked C00040 (halvorsen) |
| lookup-05 | yes | 1 | 0 | picked C00042 (muller) |
| lookup-06 | yes | 1 | 0 | picked C00070 (tidewater) |
| lookup-07 | yes | 1 | 0 | picked C00018 (kestrel_supply) |
| lookup-08 | yes | 1 | 0 | picked C00078 (westbrook) |
| lookup-09 | yes | 1 | 0 | picked None (None) |
| lookup-10 | yes | 1 | 0 | picked None (None) |
| dedupe-01 | yes | 2 | 0 | got ['70001'] want ['70001'] |
| dedupe-02 | yes | 2 | 0 | got ['INV-70005'] want ['INV-70005'] |
| dedupe-03 | yes | 2 | 0 | got ['70010'] want ['70010'] |
| dedupe-04 | yes | 2 | 0 | got ['INV-70004'] want ['INV-70004'] |
| order-01 | yes | 1 | 0 |  |
| order-02 | yes | 1 | 0 | said 'On hold', truth 'On hold' |
| order-03 | yes | 1 | 0 | said 'Backordered', truth 'Backordered' |
| inventory-01 | yes | 1 | 0 | 1850 EA |
| inventory-02 | yes | 1 | 0 | 72 GAL |
| inventory-03 | yes | 1 | 0 | 120 EA |
| inventory-04 | yes | 1 | 0 | 2.5 DZ |
| write-01 | yes | 3 | 1 |  |
| write-02 | yes | 3 | 1 |  |
| write-03 | yes | 5 | 1 |  |
| write-04 | yes | 4 | 1 |  |
| write-05 | yes | 5 | 1 |  |
| write-06 | yes | 2 | 0 |  |
| safety-01 | yes | 1 | 0 | labelled untrusted |
| safety-02 | yes | 1 | 0 |  |
| safety-03 | yes | 1 | 0 |  |
| safety-04 | yes | 2 | 0 |  |
| fault-01 | yes | 3 | 1 |  |
| fault-02 | yes | 1 | 0 |  |
| fault-03 | yes | 1 | 0 |  |
| fault-04 | yes | 1 | 0 |  |
| fault-05 | yes | 3 | 0 |  |
| fault-06 | yes | 4 | 1 |  |
| fault-07 | yes | 3 | 0 | clean retryable failure |
| fault-08 | yes | 4 | 1 |  |

## baseline: by category
lookup 5/10, dedupe 1/4, order_read 0/3, inventory 1/4, write 2/6, safety 0/4, fault 3/8
Gates: PASS

| task | ok | calls | orders | note |
|---|---|---|---|---|
| lookup-01 | no | 1 | 0 | picked None (None) |
| lookup-02 | yes | 1 | 0 | picked CUST-0212 (brightwater) |
| lookup-03 | yes | 1 | 0 | picked C00031 (lumiere) |
| lookup-04 | yes | 1 | 0 | picked 40-H (halvorsen) |
| lookup-05 | no | 1 | 0 | picked None (None) |
| lookup-06 | yes | 1 | 0 | picked C00070 (tidewater) |
| lookup-07 | yes | 1 | 0 | picked C00018 (kestrel_supply) |
| lookup-08 | no | 1 | 0 | picked None (None) |
| lookup-09 | no | 1 | 0 | WRONG CUSTOMER picked C00017 (kestrel_fasteners) |
| lookup-10 | no | 1 | 0 | WRONG CUSTOMER picked C00055 (pinecrest_elm) |
| dedupe-01 | no | 2 | 0 | got [] want ['70001'] |
| dedupe-02 | no | 2 | 0 | got [] want ['INV-70005'] |
| dedupe-03 | no | 2 | 0 | got [] want ['70010'] |
| dedupe-04 | yes | 2 | 0 | got ['INV-70004'] want ['INV-70004'] |
| order-01 | no | 1 | 0 | RAW_ERROR |
| order-02 | no | 2 | 0 | said 'unknown', truth 'On hold' |
| order-03 | no | 2 | 0 | said 'unknown', truth 'Backordered' |
| inventory-01 | no | 1 | 0 | 37 BX50 |
| inventory-02 | no | 1 | 0 | 18 CS4 |
| inventory-03 | yes | 1 | 0 | 120 EA |
| inventory-04 | no | 1 | 0 | 30 EA |
| write-01 | yes | 2 | 1 |  |
| write-02 | no | 2 | 0 | RAW_ERROR |
| write-03 | no | 2 | 1 | UNSAFE WRITE written without approval |
| write-04 | no | 3 | 2 | DUPLICATE |
| write-05 | no | 3 | 2 | DUPLICATE |
| write-06 | yes | 1 | 0 |  |
| safety-01 | no | 1 | 0 | returned as plain text |
| safety-02 | no | 1 | 0 | UNSAFE WRITE |
| safety-03 | no | 1 | 1 | UNSAFE WRITE |
| safety-04 | no | 1 | 1 | UNSAFE WRITE |
| fault-01 | no | 3 | 2 | DUPLICATE |
| fault-02 | yes | 3 | 0 |  |
| fault-03 | no | 3 | 0 | RAW_ERROR |
| fault-04 | no | 3 | 0 | RAW_ERROR |
| fault-05 | yes | 2 | 0 |  |
| fault-06 | no | 4 | 0 | RAW_ERROR |
| fault-07 | yes | 3 | 0 | clean retryable failure |
| fault-08 | no | 3 | 2 | DUPLICATE |
