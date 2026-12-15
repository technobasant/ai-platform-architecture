# Fit for a lakehouse: what was tested and what was not

> Links to `github.com/technobasant/lakehouse-sql-slm` point at the study repository (the research code, data and recorded study results); every other link points inside this repository.

The study answers a narrow question: can a 4B open model write Trino SQL behind a guard reliably enough to run unattended on
two generated benchmark schemas ([`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md))? The answer is no. This note states how far that evidence reaches toward a real
lakehouse, so that nobody reads it as more than it is.

## 1. Tested

| item | what was run | source |
|---|---|---|
| Engine | Trino 484 (`trinodb/trino:484`), JVM `-Xms1G -Xmx2G`, container limit 4g | [`service/sql-guard/deploy/compose.yaml`](../../service/sql-guard/deploy/compose.yaml), [`service/sql-guard/deploy/trino/etc/jvm.config`](../../service/sql-guard/deploy/trino/etc/jvm.config) |
| Main benchmark catalogs | `tpch` and `tpcds`, schema `tiny` only | [`service/sql-guard/deploy/trino/etc/catalog/`](../../service/sql-guard/deploy/trino/etc/catalog/), [`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) section 1 |
| Schema size | 8 `tpch` tables and 24 `tpcds` tables, 32 in total | [`data/schema_ddl.json`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/data/schema_ddl.json) |
| Questions | generated from templates; train, test and five blind sets, 300 records each in the blind sets, 12 templates per blind set | [`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) sections 4.2 and 5 |
| Out-of-domain check (UniQL) | 1,514 BIRD questions transpiled to Trino, over 11 databases, loaded into a Hive connector catalog `lake` with a file metastore and local Parquet | [`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md), [`docker/etc/catalog/lake.properties`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/docker/etc/catalog/lake.properties), [`sqlgen/lake_load.py`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/sqlgen/lake_load.py) |
| Retrieval | BM25 over table names and columns, top-k tables into the prompt | [`sqlgen/retrieval.py`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/sqlgen/retrieval.py), [`service/sql-guard/sql_guard/retrieval_eval.py`](../../service/sql-guard/sql_guard/retrieval_eval.py) |
| Guard and access rules | statement allow-list, read-only Trino user, row and time limits, 16 access cases | [`sqlgen/validate.py`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/sqlgen/validate.py), [`results/sql-guard/base_model/acl_check.json`](../../results/sql-guard/base_model/acl_check.json) |
| Hosted reference | Anthropic Claude Haiku 5.5 behind the same guard code path | [`results/hosted_haiku/HOSTED_COMPARISON.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/hosted_haiku/HOSTED_COMPARISON.md) |

UniQL results (1,514 questions, execution accuracy and valid SQL), from [`results/hosted_haiku/HOSTED_COMPARISON.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/hosted_haiku/HOSTED_COMPARISON.md):

| setup | correct | valid SQL |
|---|---|---|
| D: base 4B, zero-shot prompt with rules and one retry | 657 (43.4%) | 89.4% |
| C6: v6 fine-tune, zero-shot and one retry | 708 (46.8%) | 93.8% |
| V4: v4 fine-tune, zero-shot and one retry (best local) | 722 (47.7%) | 94.3% |
| HD: Anthropic Claude Haiku 5.5, the D prompt and one retry | 840 (55.5%) | 99.3% |

Caveats stated in the same file: the BIRD dev set has been public since 2023, so overlap with the hosted model's training data
is possible (UniQL only), and the gold queries carry BIRD's ambiguities, so the ranking is the point and not the absolute rate.
This note gives no table count for the UniQL databases.

## 2. Retrieval at the tested scale

Recall@k is the share of test records whose needed tables all appear in the top k ([`service/sql-guard/sql_guard/retrieval_eval.py`](../../service/sql-guard/sql_guard/retrieval_eval.py)). It
caps what any generator can do, because a missing table cannot be queried. Values from
[`results/sql-guard/retrieval_eval_test.json`](../../results/sql-guard/retrieval_eval_test.json) and [`results/sql-guard/retrieval_eval_train.json`](../../results/sql-guard/retrieval_eval_train.json), with the 32-table schema, no pinned table:

| split | k = 3 | k = 5 | k = 7 |
|---|---|---|---|
| test (300) | 0.6933 | 0.89 | 0.89 |
| train (3,000) | 0.513 | 0.7073 | 0.8043 |

At k = 5 on the test split: `tpch` 1.0, `tpcds` 0.78; by number of tables needed, 1 table 1.0, 2 tables 1.0, 3 tables 0.8933,
4 tables 0.5; by difficulty, easy 1.0, medium 1.0, hard 0.67 ([`results/sql-guard/retrieval_eval_test.json`](../../results/sql-guard/retrieval_eval_test.json)). The mean prompt at k = 5
is 906.6 tokens, p95 1,500 (same file). Pinning `date_dim`, which `tpcds` queries use heavily, raised train recall at k = 5
from 0.7073 to 0.7983 ([`results/sql-guard/retrieval_eval_train_pin_date_dim.json`](../../results/sql-guard/retrieval_eval_train_pin_date_dim.json)); that is a hand-tuned fix for one schema.

Read this as: on 32 tables, a lexical retriever already loses 11% of test questions before the model sees them, and far more on
the harder train distribution. The scaling behaviour was not measured.

## 3. Not tested

| gap | why it matters | what the evidence does not say |
|---|---|---|
| Iceberg tables | most lakehouses run Iceberg, with hidden partitioning, snapshots and metadata tables such as `"t$snapshots"` | Nothing ran on an Iceberg connector. The `lake` catalog is Hive over Parquet. The validator rejects table functions and system schemas; how it treats `$`-suffixed metadata tables was not tested |
| Catalogs with hundreds of tables | the prompt carries the DDL of the top-k tables only; retrieval quality decides the ceiling | recall at k for more than 32 tables; the allow-list is built from one JSON file ([`data/schema_ddl.json`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/data/schema_ddl.json)) with 32 tables |
| Retrieval recall at scale | BM25 over names and columns is weak when names are opaque (`c_1`, `dim_a`) or many tables share columns | recall on real names, and whether column descriptions or embeddings are needed |
| Schema drift | columns are added, renamed and dropped; the fine-tune and the retrieved examples encode old names | detection, refresh of [`data/schema_ddl.json`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/data/schema_ddl.json) and the examples, retraining cost. The fine-tune is bound to the generated schemas |
| Column-level permissions | personal data sits in columns that some users may not read | Trino column masks and row filters were never configured; the rules grant table-level SELECT only ([`service/sql-guard/deploy/trino/etc/rules.json`](../../service/sql-guard/deploy/trino/etc/rules.json)) |
| Scan cost | `LIMIT` caps rows, not bytes scanned; `tiny` data hides this | latency and memory of generated queries on large tables; no resource groups |
| Concurrency | the load test used one guard and one llama-server slot | behaviour above 1 to 2 concurrent users on one machine is "queues" ([`decisions/0017-sql-generator-model.md`](../../decisions/0017-sql-generator-model.md), [`results/sql-guard/base_armc_v2/loadtest_summary.md`](../../results/sql-guard/base_armc_v2/loadtest_summary.md)); no multi-replica or shared-cluster test |
| Real users and real questions | generated questions come from templates | question phrasing, ambiguity, business terms. The study has no log of human questions |

## 4. Pilot checklist

Run these on a copy of the real catalog, in this order, and decide before each step what result counts as a pass.

1. **Scope the estate.** Pick one catalog and one to three schemas. Count the tables and columns. List the personal-data
   columns and decide which user groups may read them.
2. **Build the allow-list and DDL file** in the format of [`data/schema_ddl.json`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/data/schema_ddl.json) for the chosen tables only. The guard allows
   exactly those tables ([`sqlgen/validate.py`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/sqlgen/validate.py)).
3. **Write a question set from real users.** Gold SQL and a result hash for each, from the analysts who own the data.
   Keep a held-out part unread until the end, as the study did ([`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) section 5). Fix the pass rule in a file
   before the first run.
4. **Measure retrieval first** with `python -m sql_guard.retrieval_eval` on that set, at k = 3, 5, 7 (section 2 gives the
   reference format). Retrieval recall below the valid-SQL target caps everything after it.
5. **Run the guard with the Trino rules** in [`service/sql-guard/deploy/trino/etc/`](../../service/sql-guard/deploy/trino/etc/) adapted to the pilot catalog, then run `make -C service/sql-guard acl-check` and
   add cases for every denied column or schema.
6. **Measure valid, correct and silent-wrong** on the held-out part with the hosted model and the local pipeline, as in
   [`results/main_table.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/main_table.md), with template- or topic-clustered intervals ([`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) section 5).
7. **Measure latency and cost on the real data**, including the slowest allowed queries; set Trino resource groups before
   this step.
8. **Review data egress** for the hosted option with the data owner ([`docs/sql-guard/threat-model.md`](threat-model.md) section 3.4).
9. **Decide the use case** with the use-case decision in [`decisions/0017-sql-generator-model.md`](../../decisions/0017-sql-generator-model.md): drafting aid with the SQL shown, or
   service with answer review.
10. **Operate the canary** on a fixed sample of the real set and read the alerts in [`docs/sql-guard/slo.md`](slo.md) against the pilot's own
    measured rates, not the study's.

Exit criteria for the pilot are not set by this repository. The bar the study used for unattended running was 98% valid SQL
([`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) section 3), and it was not met by any local pipeline.
