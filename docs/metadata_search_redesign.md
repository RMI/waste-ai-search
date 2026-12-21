# Metadata Search Redesign — Proposed Plan

Status: **proposal, not implemented.** Decisions Q1–Q6 settled; open items in the last section.

## 1. What changes

| Area | Today | Proposed |
|---|---|---|
| Input | `inputs/pilot_sites.csv` (150 pre-filtered rows, old column names) | `inputs/consolidated_sites.csv` (15,537 folded facilities from `consolidation.consolidated_facility`) |
| Output grain | 1 row per candidate, source flattened onto it; conflicts exiled to a second sheet | 3 levels: **evidence** → **resolved** → **sources** |
| Source credibility | 4 bare labels, self-assigned, never used | Written rubric, rule-capped, gates promotion |
| Categorical values | Lowercase, 7-value vocabularies, unvalidated | Live DB enums, Title Case, validated (see §10) |
| Baseline authority | Baseline always wins ("do not overwrite") | Baseline tiered by its own datasets; relative credibility arbitrates |
| Agreement | Unrepresentable | First-class: `Confirmed baseline`, plus `agreeing_source_count` in the review queue |

Verification scope stays the 8 substantive attributes (Q1). The other ~32 seed columns are **not** sent to the agent; `contributing_data_sources` is read by the pipeline only, for baseline tiering.

## 2. The three-level schema (Q5)

### Level 1 — `Evidence` (one row per source-backed claim)

`evidence_id`, `run_id`, `dataset_version`, `site_id`, `internal_facility_id`, `attribute_name`,
`claimed_value`, `claimed_unit`, `normalized_value`, `normalized_unit`, `unit_conversion_note`,
`value_basis`, `value_date`, `agent_confidence`, `source_id`, `source_tier`, `agent_proposed_tier`,
`tier_rule_applied`, `evidence_summary`, `quoted_evidence_short`, `search_terms_used`,
`promotion_eligible`, `exclusion_reason`, `record_created_date`

One claim, one source, one row. A claim backed by three sources becomes three rows sharing an
`attribute_name` — which is what makes agreement countable.

### Level 2 — `Resolved` (one row per site × attribute)

`site_id`, `internal_facility_id`, `site_name`, `country_iso3`, `attribute_name`,
`baseline_value`, `baseline_source_datasets`, `baseline_tier`, `resolved_value`, `resolved_unit`,
`resolution`, `resolution_rule`, `winning_evidence_id`, `winning_source_tier`,
`winning_source_url`, `best_tier_available`, `value_date`, `confidence_score`,
`validation_status`, `reviewer`, `reviewed_date`, `researcher_notes`

Five columns proposed during design were later dropped as unhelpful in review
(`baseline_carried_from_earlier_year`, `baseline_staleness_note`, `agreeing_source_count`,
`dissenting_source_count`, `credibility_margin`). The staleness penalty and the margin are
still computed; they just no longer report themselves on every row.

`resolution` ∈ `Confirmed baseline` · `Filled empty baseline` · `Overrides baseline` ·
`Conflict - needs review` · `Conflict - lower credibility` · `Calculated` · `Not found`

This absorbs today's `Conflicting_Values` sheet — a conflict becomes a `resolution` state, not a
separate file. One place to answer "what do we now believe about this field, and why."

### Level 3 — `Sources` (deduped registry, keyed by normalized URL)

`source_id`, `url_normalized`, `url`, `source_title`, `publisher`, `publisher_class`,
`source_tier`, `tier_rule_applied`, `publication_date`, `has_publication_date`, `language`,
`source_type`, `paywall_flag`, `subscription_followup_needed`, `first_seen_run_id`,
`times_cited`, `cited_site_count`

Today the same regulator PDF cited by 40 sites produces 40 unrelated `Source_Log` rows. Dedup by
normalized URL makes a source a reusable entity whose tier is assigned once.

Retained as-is: `ReadMe`, `Run_Config`, `WasteSite_Base`, `Supplementary_Leads`,
`Foundry_Run_Log`, `Parse_Warnings`, `Definitions`, `WasteSite_Aliases`.

## 3. Credibility model (Q2)

Tier is assigned locally from `source_type` + `publisher` (see §3.1), not taken from the agent.

| Tier | Publisher class |
|---|---|
| Tier 1 | Regulator, environmental agency, official permit or registry, operator's own disclosure |
| Tier 2 | Peer-reviewed literature, IFI / UN / development-bank dataset, government statistical office |
| Tier 3 | Established news outlet, industry trade press, established NGO field report |
| Tier 4 | Aggregator, wiki, blog, undated or unattributed page |
| **Tier 5** | Source type could not be established (`source_type: Other`, or absent) |

Rules applied locally, after the agent answers, and recorded in `tier_rule_applied`:

- **Undated cap** — no `publication_date` caps a source at Tier 3 regardless of publisher.
- **No silent defaults.** Delete `psource.get("source_tier", "Tier 3")`; absent tier → Tier 5.
- **No coercion to Tier 4.** `validate_category` mapped unrecognized values to `allowed[-1]`;
  source_tier gets an explicit Tier 5 path instead, so "unparseable" never reads as "assessed".
- **Tier is a local decision.** The agent proposes `publisher_class`; the rubric assigns the tier.

## 3.1 Why the agent's tier cannot be trusted (measured)

Re-scored the 72 source entries in `outputs/runs/*/raw_foundry_responses/`. The agent fills
`source_tier` on every source — nothing is missing — but assigns the **same source class to
different tiers**:

| `source_type` | T1 | T2 | T3 | T4 |
|---|---|---|---|---|
| News report | 0 | **21** | **4** | **1** |
| Journal article | **1** | **3** | 0 | 0 |
| Operator website | **1** | **2** | 0 | 0 |
| Operator website / company profile | 0 | 0 | **3** | 0 |
| Other | 0 | **5** | **4** | **1** |
| Regulator | 12 | 0 | 0 | 0 |
| Regulator / Court decision | 4 | 0 | 0 | 0 |
| Municipal document | 3 | 0 | 0 | 0 |
| EIA | 2 | 0 | 0 | 0 |
| Map / coordinate directory | 0 | 0 | 0 | 3 |
| Newswire | **1** | 0 | 0 | 0 |
| Academic journal | 0 | **1** | 0 | 0 |

Regulatory sources are self-consistent. Everything else is not:

- **News spans three tiers.** 21 news reports sit at Tier 2 — above the Tier 3 the rubric assigns.
  Under §4 gating that is the difference between overriding a baseline and not.
- **Peer-reviewed journals span Tier 1–2** across four publisher spellings.
- **Operator sites span Tier 1–3**, and "Operator website / company profile" is a third-party
  directory listing, not operator disclosure — the label overstates its own authority.
- **`Other` is a 10-entry dumping ground** spread across Tier 2–4 with no discernible rule.
- **18 of 72 sources (25%) carry no publication date**, so the undated cap is load-bearing, not
  a corner case.

**Consequence for the design:** `source_type` and `publisher` are populated reliably; `source_tier`
is not. So the rubric derives tier **locally** from `source_type` + `publisher`, and the agent's
number is retained only as `agent_proposed_tier` for audit and drift monitoring. This also requires
`source_type` to become a **closed vocabulary** in `DEFINITION_VALUES` — today it is free text, which
is how composites like `Regulator / Court decision` and `ScienceDirect / academic journal` appear.

Separately, this scan found existing schema drift: responses contain `found_latitude` and
`found_longitude`, neither of which is in `TARGET_ATTRIBUTES` (it defines `found_coordinates`), so
`validate_foundry_payload` flags them as unsupported and the pipeline drops them.

## 4. Promotion gating (Q3)

| Candidate tier | Empty baseline | Non-empty baseline |
|---|---|---|
| Tier 1–2 | Auto-approved, unless an exception sends it to an SME | Not used |
| Tier 3 | SME review | Not used |
| Tier 4 | SME review | Not used |
| Tier 5 | SME review | Not used |

**This table reflects the rules since F41.** The original proposal routed Tier 4 and below to leads
in both columns, and auto-validated Tier 1–2 fills. F1 let any tier fill an *empty* baseline. F36
reviewed every fill, and let a Tier 1–2 source override a baseline, for review, with weaker
contradictions going to leads. F41 approves Tier 1–2 fills automatically again, as batch 1 did,
except where the same page and name are cited for two or more of our sites, the source places the
facility more than 5 km from ours, or it says Not a Waste Facility. Only fills of empty fields load
now: a value that would change ours, or confirms it, is listed in `found_values.csv` as not used.

## 5. Baseline tiering and arbitration (Q6)

Seed `contributing_data_sources` is a `+`-joined token list. All 9 distinct tokens across the
15,537 seeded facilities, with counts (**Q7 settled except the two marked**):

| Token | Facilities | Tier | Rationale |
|---|---|---|---|
| `osm_2022` | 7,356 | 4 | Crowdsourced, unattributed |
| `lmop_2024` | 2,625 | 1 | US EPA Landfill Methane Outreach Program |
| `mexico_inegi_2016` | 2,202 | 1 | National statistics institute (raised from T2 per Q7) |
| `eprtr_2022` | 1,731 | 1 | EU industrial emissions registry |
| `gpw_2021` | 1,720 | 4 | Gridded population model — not a facility observation |
| `usa_ghgrp_2026` | 1,328 | 1 | US EPA mandatory GHG reporting |
| `waste_atlas_landfills_2013` | 560 | 3 | Compiled secondary dataset, aging |
| `canada_ghgrp_2021` | 132 | **1 — proposed** | Canadian federal GHG reporting, analogous to `usa_ghgrp` |
| `waste_atlas_dumpsites_2013` | 91 | **3 — proposed** | Same family as `waste_atlas_landfills_2013` |

Resulting `baseline_tier` distribution: **T1 6,566 · T3 224 · T4 8,584 · unassigned 163**
(the 163 carry only the two unmapped tokens). Every facility has at least one token, so there is
no empty-provenance case to handle.

The distribution is bimodal by design consequence: **55% of facilities sit at T4** (`osm_2022` /
`gpw_2021`) and are freely correctable by any credible source, while **42% sit at T1** and can only
be corrected by equal-tier evidence routed through human review.


`baseline_tier` = best tier among contributing tokens. Arbitration:

| Comparison | Resolution |
|---|---|
| Candidate agrees with baseline | `Confirmed baseline` |
| Baseline empty, candidate ≤ Tier 3 | `Filled empty baseline` |
| Candidate tier **better** than baseline tier | `Overrides baseline` |
| Candidate tier **equal** to baseline | `Conflict - needs review` |
| Candidate tier **worse** than baseline | `Conflict - needs review`, baseline retained, low review priority |

`credibility_margin` = `baseline_tier − winning_source_tier` records how decisively the evidence
beat the incumbent. It is computed but no longer emitted to `resolved.csv`. This is the rule that lets an EPA filing correct an `osm_2022`
name while the same filing against `usa_ghgrp_2026` goes to a human.

## 6. Prompt changes

- Ship tier **definitions**, not bare labels.
- Require `publisher_class` and `publication_date`; state the undated→Tier 3 cap explicitly.
- Fix site context for the new seed: drop `point` and `data_source`; keep `site_id`, `site_name`,
  `country_iso3`, `latitude`, `longitude`, `input_area_square_meters`, `municipality`, `admin1`,
  `admin2`, `formatted_address`. *Since F37* `latitude` and `longitude` are rounded to 2 decimals
  and `formatted_address` is dropped, so the prompt holds nothing worth copying as a location.
- Replace *"Do not overwrite non-empty baseline values"* with *report what sources say and cite it;
  the pipeline arbitrates.* The current wording suppresses exactly the high-credibility corrections
  Q6 is meant to capture.
- Attach **all** sources to a claim rather than relying on first-listed. `primary_source()` is
  replaced by best-tier selection.

## 7. Module plan

| File | Change |
|---|---|
| `schema.py` | Restructure. New header constants, `SOURCE_TIER_DEFINITIONS`, `BASELINE_DATASET_TIERS`, resolution enum. Old header constants deleted. |
| `credibility.py` | **New.** Tier normalization, publisher-class → tier, undated cap, baseline tiering, promotion gate. Pure functions. |
| `arbitration.py` | **New.** `resolve(site, attribute_name, evidence) -> resolved_row`. Pure. |
| `run_context.py` | **New.** Shared run scaffolding: `PipelineConfig`, output paths, cached-response IO, agent client. Depends on neither phase. |
| `search.py` | **New.** Phase 1: site selection, prompting, tool-failure retry, run log. The only phase that costs money. |
| `arbitrate.py` | **New.** Phase 2: evidence extraction, arbitration, and every output. Pure and offline. |
| ~~`pipeline.py`~~ | Removed. It had grown to 907 lines holding both phases; split into the three modules above. |
| `prompt_builder.py` | §6. |
| `workbook_io.py` | New sheets, validations, conditional formatting on `resolution`. |
| `seed_source.py` | Pass `internal_facility_id` and `contributing_data_sources` through to the pipeline. |

`credibility.py` and `arbitration.py` are pure and DB-free so the rubric is unit-testable without
network or database — the same split that made `seed_source.fold_facility_rows` testable.

## 8. Phasing

1. **Schema + credibility primitives** — `schema.py`, `credibility.py`, tests. No behavior change.
2. **Arbitration** — `arbitration.py`, tests against synthetic evidence sets.
3. **Pipeline rewire** — three-level emission, prompt changes, workbook. Re-run pilot, diff against
   `outputs/runs/foundry_pilot_10` to see what the new gating would have changed.
4. **Scale** — only after (3) is reviewed on real output.

**Correction to the original phasing.** The plan assumed the existing raw responses under
`outputs/runs/*/raw_foundry_responses/` could be replayed to show what the new gating changes.
They cannot: `pilot_sites.csv` and `consolidated_sites.csv` use **different `site_id` spaces**.
All 10 old pilot IDs exist in the new seed and **none of them refer to the same facility** —
`11467` was "Abule Egba Landfill" (NGA) and is now a Canadian "domestic landfill". Replaying old
responses against the new seed attaches correct findings to the wrong facilities.

The replay is therefore only a code smoke test, not a data comparison. What *does* survive the ID
mismatch is the source-level tier analysis, because it depends on the sources in the responses and
not on which facility they were matched to: re-scoring them moved **31 of 56 evidence rows (55%)**,
dominated by 19 news reports demoted Tier 2 → Tier 3. Comparing gating outcomes requires a fresh
run against the new seed.

## 10. Standardized facility spec conformance

`inputs/StandardizedFacilityTableSpecification.md` is **live, not aspirational**:

- The 5 categorical enums it defines exist in Postgres now (`facility_status`, `facility_type`,
  `cover_type`, `gccs_energy_project_type`, `gccs_current_project_status`) and their labels match
  the document exactly.
- `transformed.transformed_*` **are** the spec's standardized source tables — 43 columns each, one
  table per `data_source` token, 11 of them (`transformed_osm` holds 8,627 rows).
- The referenced `sql/standardized_facility.sql` is **not present in this repo**, and no
  `std_facility_tbl_*` table exists. The enums are the only machine-readable contract available.

So the pipeline shape is: `transformed.transformed_<source>` → merge → `consolidation.consolidated_facility`
(our seed). AI search is another *source*, which means its natural output is a spec-conformant
standardized table that merges like any other. **Since F36** ingestion #261 builds that table from
reviewed values (since F41, from `accepted_values.csv`), and this repository no longer writes one,
so the mismatches in §10.3 are ingestion's to handle.

### 10.1 Every categorical value the agent returns is invalid (measured)

Checked the 21 categorical values in the existing raw responses against the live DB enums:

| Attribute | Agent returned | Valid? |
|---|---|---|
| `facility_status` | `'closed'` ×5, `'inactive'` ×3, `'active'` ×2 | **0 / 10 valid** |
| `facility_type` | `'sanitary landfill'` ×7, `'controlled dumpsite'`, `'legacy landfill'`, `'dumpsite'`, `'landfill'` | **0 / 11 valid** |

Two independent causes:

1. **Casing.** `DEFINITION_VALUES` is lowercase; the enums are Title Case. `'active'` ≠ `'Active'`.
   This alone invalidates every value.
2. **Vocabulary.** `DEFINITION_VALUES` offers values the database does not have. `facility_status`
   has **7** entries against the enum's **2** — and `'closed'`, the most frequently returned status,
   is not one of them. `facility_type` offers `open dump`, `transfer station`, `legacy landfill`,
   `unknown`; the enum has none of those and adds `Incineration Facility`, which we never offer.
   `'landfill'` appeared in output without being in either list — free-form leakage.

Nothing catches this today: `FIELD_TO_DEFINITION` omits `facility_status` and `facility_type`, so
`validate_category` never runs on them.

### 10.2 Units are in better shape than enums

For the 8 in-scope attributes, only mass conversions apply, and `unit_converter.py` covers them:
kg→t and US short tons→t both match the spec (0.90718474 vs the spec's 0.907185). Reported units
were all parseable (`metric tonnes per year`, `metric tonnes/year`, `metric tonnes`).

Latent gaps, unreachable while scope stays at 8 attributes but required if it widens:

| Spec conversion | Status |
|---|---|
| feet → meters (×0.3048) | missing — needed for `waste_depth_meters` |
| square feet → m² (×0.092903) | missing — needed for `area` |
| acres → m² (×4046.856) | missing — needed for `area` |
| ft³ CH₄ → kg CH₄ (×0.0192) | missing — needed for any `gccs_*` |
| MMCFD → t CH₄/year | missing — needed for any `gccs_*` |
| **Fractions 0–1, not percent** | not enforced — `gccs_ch4_percent`, `oxidation`, `mcf`, all `*_percent_by_weight` |

`unit_converter.py` also supports long tons and pounds, which the spec's table does not list.

### 10.3 Structural mismatches

| Issue | Detail |
|---|---|
| `has_biocover` | Not a spec column at all. The spec has `has_cover` (bool) + `cover_types` (array of `cover_type`, which includes `'organic cover'`). |
| `found_coordinates` | Spec has **separate** numeric `latitude` / `longitude`. We emit one `"lat, lon"` string. The `found_latitude`/`found_longitude` values flagged as drift in §3.1 are in fact spec-aligned. |
| `year` semantics | Spec: one record per facility-year, and *"a source record may be transformed into multiple standardized records when different measurements refer to different years."* `Resolved` is per facility-attribute, so emitting spec records requires a year pivot off `value_date`. |
| `data_source` | The enum has 11 tokens and none for AI search. A spec-conformant table needs a new one. |
| `facility_id` | Spec types it **text**; our `internal_facility_id` is an integer. |
| Missing baseline tiers | `sinir_2024` and `manual_entry` are in the spec's `data_source` list but absent from the seed, so Q7/Q13 do not cover them. |

## 9. Decision log

All settled. Where an answer overrode my recommendation it is marked.

| # | Decision | Outcome |
|---|---|---|
| Q1 | Verification scope | 8 substantive attributes; other seed columns not sent to the agent |
| Q2 | Credibility rubric | Four bands on publisher class; undated caps at Tier 3 |
| Q3 | Gating | Tier gates promotion; Tier 4 / Tier 5 never auto-validate (later relaxed for empty baselines by F1) |
| Q4 | Output target | Read DB → write CSV; no DB writes without explicit go-ahead |
| Q5 | Row grain | Three levels: Evidence → Resolved → Sources |
| Q6 | Baseline authority | Baseline tiered by its own datasets; relative credibility arbitrates |
| Q7 | Dataset tiers | As drafted, except **`mexico_inegi_2016` raised to T1** (overrode T2) |
| Q8 | Agreements | One Resolved row always; Evidence capped at 2 rows per confirmation |
| Q9 | Tier 3 escalation | No — hard floor kept |
| Q10 / Q16 | Staleness | Backfilled baselines lose one tier past a 3-year gap, floored T3, mass attributes only |
| Q11 | `has_biocover` baseline | Superseded by Q22 |
| Q12 | Calculated distance | `Resolved` with `resolution = Calculated`, no tier |
| Q13 | Missing tokens | `canada_ghgrp_2021` → T1, `waste_atlas_dumpsites_2013` → T3 |
| Q14 | Format at scale | Workbook for small runs, CSV above |
| Q15 / Q30 | Auto-validation | Confirmations auto-validate; Tier 1–2 fills auto-validate; Tier 3 fills reviewed. **Reversed by F36.** Tier 1–2 fills are approved automatically again since F41, with three exceptions; a confirmation is not loaded. |
| Q17 | Re-run semantics | Split `search` / `arbitrate`; arbitration rebuilds from cache |
| Q18 | Old constants | Deleted |
| Q19 | Standardized table | Emitted as a fourth artifact. **Reversed by F36:** ingestion builds it from reviewed values. |
| Q20 / Q26 | Categorical mapping | Collapse onto DB enums; **`landfill` → `Sanitary Landfill`** (overrode my NULL / lead-only recommendation — see risk note below) |
| Q21 | Enum source of truth | Generated from the DB into a committed module |
| Q22 | `has_biocover` | Dropped; `cover_types` searched instead |
| Q23 | Coordinates | Split into `found_latitude` / `found_longitude` |
| Q24 | Year | **One record per facility, `year` = latest year of record** (overrode the per-year pivot). **Moot since F36:** this repository no longer builds the standardized table. |
| Q25 | New token | `ai_search_2026`; `sinir_2024` → T1, `manual_entry` → T3 |
| Q27 | `facility_id` | `internal_facility_id` as text; rows only where something was promoted. **Moot since F36:** this repository no longer builds the standardized table. |
| Q28 | Confirmations | Included in the standardized table. **Reversed by F36:** a confirmation is neither queued nor loaded. |
| Q29 | Search mode | **Gap-fill** — only attributes empty for that facility are requested |
| Q31 | SME artifact | Filtered review queue workbook; other levels are CSV sidecars |
| Q32 | Cost | Site delay 3s; prompt trimmed to the requested attributes |
| Q33 | Credibility is attribute-dependent | A coordinate directory is Tier 3 **for coordinates only**, Tier 4 for everything else. Wikis stay Tier 4 even for coordinates. |
| Q34 | Identity gate | Found coordinates more than 5 km from the seed withdraw auto-validation for that whole site. Since F36 nothing is auto-validated, so it only adds its note. **Replaced by F38:** each source is matched to the site it is about. F41 brings back a 5 km check, per source: a Tier 1–2 source placing the facility more than 5 km from ours goes to SMEs instead of being approved automatically. |
| F1 | Fills bypass the credibility floor | An **empty** baseline is filled at any tier. Tier still decides auto-validation vs review (until F36, which reviews every fill, and again since F41). Reverses part of Q3. |
| F2 | Conflicts route by relative tier | Candidate better than baseline → review. Equal → review. Worse → leads. |
| F3 | Leads stay out of the queue | Lead-routed rows get `validation_status = Routed to leads` and are excluded from `review_queue.csv`. |
| F4 | Closure emphasis | `closing_year` is flagged REQUIRED for inactive sites, with upfront emphasis when the baseline or the name already says closed. |
| F5 | Coordinate review threshold | Coordinate differences under **0.5 km** auto-validate instead of queueing (1 km until WP-552). **Removed by F36.** |
| F6 | Widened attribute set | Added `waste_depth_meters`, `has_cover`, 4 GCCS methane quantities, 2 GCCS project enums, `gccs_collection_efficiency`. 20 requestable attributes, up from 11. |
| F7 | GCCS gated on gas collection | The 7 GCCS attributes are requested **only** where gas collection is known present. Unknown is deferred, not dropped. |
| F8 | Two-pass seed refresh | `refresh-seed` merges a run's promoted values back into the seed, so a facility whose gas collection is discovered on pass 1 gets its GCCS attributes on pass 2. |
| F9 | Search-tool failure is detected and retried | The agent's tool failure arrives as a valid JSON response, invisible to exception-based retry. Now detected, retried automatically (3 attempts, 20s apart), and reported. |
| F10 | Cumulative run log | A resumed or retried search merges into `foundry_run_log.csv` instead of replacing it. |
| F14 | Country scope | USA and (since F26) Brazil excluded by default. Brazil, when searched: coordinates only, and only where `is_location_exact` is FALSE — 3,913 of 4,225 SINIR sites (F26). Sites with nothing to ask are dropped from selection. |
| F13 | `area` and `has_biocover` added | 22 requestable attributes. `has_biocover` is a **new 44th standardized column**, not yet in the published spec. `waste_depth_meters` was already searched. |
| F12 | Per-attribute baseline provenance | Baseline tier comes from `consolidation.value_resolution_ledger`, joined per attribute, instead of the facility-level composite. `baseline_source` is published in `resolved.csv` and the review queue. |
| F15 | Schema realigned to upstream `8c0bb3fe` | `area` → `area_square_meters`; `waste_depth_meters` (numeric) → `waste_depth` (derived category `<=5m` / `>5m`); `has_biocover` is now spec-defined rather than a local 44th column, and is read from `consolidated_facility` instead of always gap-filled. The spec is vendored against a pinned upstream commit (`scripts/sync_schema.py`), so F6 and F13 above record the pre-rename state. |
| F16 | Seeded from the database, not a file | `search` and `run` read `consolidation.consolidated_facility` directly; `inputs/` is gone. `--input-csv` remains for a pinned or offline corpus and for the pass-2 follow-up. Each database-seeded run writes `seed.csv` into its own run directory, so what it searched is still recoverable. The rows above describing `inputs/` record the pre-F16 layout. |
| F17 | Not a Waste Facility (WP-525) | Facilities known only from OSM or Global Plastic Watch may get `facility_type = Not a Waste Facility` when a source says the site was never a waste site. Silence leaves facility_type empty, never a negative. Closure is explicitly not a contradiction. Promoted like any facility_type and always routed to review. The value is pending upstream: the DB enum and `chk_facility_type` reject it until extended. The prompt premise no longer asserts every site is a disposal facility. |
| F18 | Trusted names are not re-searched (WP-531) | `found_facility_name` is skipped where the seed's name came from a Tier 1–2 source — about 10,609 of 19,492 facilities. Reverses Q30 for those facilities only: identity rests on coordinates, which are still requested everywhere, so the Q34 gate is unaffected. Accepted because those names mostly came through translation, and comparing the agent's local-language name with the English seed name produced conflicts that were translation noise. Requires per-attribute provenance; the facility-wide composite is never used, since it would credit an OSM name with a regulator's tier. |
| F19 | Operator searched, review layer only (WP-531) | `operator` is a gap-fill attribute: the company, municipality or agency running the site, not the owner or regulator. The upstream spec has no column for it, so it is kept out of the standardized table until one exists. |
| F20 | Original names in every output (WP-531) | `site_name`, `original_site_name` and `source_language` sit side by side in Review_Queue, Leads, Contradictions, `resolved.csv` and `evidence.csv`, filled in one pass keyed by site. Review_Queue gains an editable `translation_note` beside them. |
| F21 | What distinguishes the facility types (WP-531) | A live check on Manresa (18133) found the new definitions alone still yielded Controlled Dumpsite, auto-validated from a Tier 1 source: the agent read compaction against the Controlled Dumpsite definition. The guidance now states that compaction, cover and access control occur at both types and only engineered containment decides it, and - for the EU27 and EEA only - that a landfill accepting waste after July 2009 is bound by the Landfill Directive and is a Sanitary Landfill unless a source says otherwise. Re-checked on five Catalan sites: 5/5 Sanitary Landfill, two from described engineering and three from the Directive, all routed to review. |
| F22 | Workbook-safe text and links | Characters openpyxl rejects are replaced with a space in every cell, since one would abort the whole workbook. Hyperlink targets are made safe - raw spaces and non-ASCII percent-encoded, non-ASCII hosts IDNA-encoded - while the cell shows the source's URL unchanged; existing `%` escapes are never decoded (the refining-ai-search RDP-63 lesson). Only `http`/`https` links are clickable, and none beyond Excel's 2,079-character limit. |
| F23 | Source links checked (WP-533) | Ported from refining-ai-search RDP-63. Cited URLs are fetched at the end of the search phase and given OK / Broken / Unverified verdicts in `link_check.json`; arbitration only reads them, so it stays offline. A Broken source is treated like one with no URL - not promoted, routed to Leads - unless `--keep-broken-link-evidence`. Unverified is never touched. |
| F24 | Blob storage and SharePoint (WP-534) | Run folders mirror to Azure Blob (adapted from refining-ai-search RDP-52): pull before searching so paid responses are reused, push after each search pass and after arbitration, never overwrite local files on pull. Used once configured, local until then. Review workbooks are copied into a OneDrive-synced SharePoint folder; a copy an SME has edited or has open is never overwritten. |
| F25 | `resolved.csv` keeps only auto-validated values (WP-542). **Superseded by F36:** it is written header-only. | Only rows that are promoted (`Confirmed baseline`, `Filled empty baseline`, `Overrides baseline`), `Auto-validated` and carry a value are written - on `pilot10_v7`, 8 of 145 rows are kept; 14 are in the review queue, 120 were `Not found`. Needs-review rows live in the review workbook until an SME promotes them. The full set is still built in memory, so the review queue, Contradictions and the standardized table are unchanged. The pass-2 refresh reads `resolved.csv` plus `review_queue.csv`, so a gas collection system awaiting review still unlocks the follow-up. |
| F26 | Brazil SINIR municipality in the prompt (WP-543) | SINIR coordinates are a municipality centre and most names are generic ("Lixão"). The seed now carries SINIR's recorded municipality and state (`facility_city_location` named via `raw_sinir_general_city_data`) into `municipality`/`admin1` - all 3,913 inexact sites. On the same 20 sites: without it, 3 locations came back, all wrong (two other facilities 140 and 237 km away, one city hall); with it, 0 came back, and the agent identified the real facility in research and government reports that publish no readable coordinates. Web search improves precision here but finds no coordinates; matching against OSM/GPW landfills within the municipality is the likelier fix. So Brazil joins the US in `DEFAULT_EXCLUDED_ISO3`; `--iso3 BRA`, `--site-ids` or `--include-excluded-countries` still searches it. |
| F27 | Bing queries counted; retries capped (WP-545) | Each response's `web_search_call` items list the queries Bing was sent; their count, summed over every attempt, is logged per site as `web_searches` (adding up across resumed runs and follow-up passes) and totalled per run. Foundry-error and search-tool retries both default to 2, so a site runs the agent at most 4 times instead of 9. One live site with 12 attributes made 39 queries. A budget asked for in the prompt was ignored (233 vs 235 queries on the same 10 sites), so searches are capped with the Responses API's `max_tool_calls` (default 6 per attempt, `--max-web-searches`), which Foundry enforces: 189 queries on those sites, with similar values found. Each search sends ~4 queries, so the cap is on searches. |
| F28 | Sites searched in parallel (WP-546) | `search` runs `--workers` sites at once (default 4) on a thread pool; a search is mostly waiting on Foundry. The WP-545 10 sites took 1 min 36 s with 4 workers against about 4 minutes one at a time (hung site excluded), with no 429s. Each thread has its own client, because a client holds the Bing count of the site it is searching. The SIGALRM site timeout works only on the main thread, so `--hard-site-timeout-seconds` is now enforced in the client: each call runs in a daemon thread and is abandoned at the deadline, and no retry starts past it. That also ends the WP-545 case where a timed-out site was retried for another 15 minutes. Past runs: median call 41 s, p99 98 s, so 240 s cuts off only hung calls. |
| F29 | Trusted coordinates are not re-searched | `found_latitude` and `found_longitude` are skipped where both seed coordinates came from a Tier 1–2 source, as F18 does for the name: 4,063 of 12,122 searchable sites (Mexico INEGI 2,202, E-PRTR 1,729, Canada GHGRP 132), all with exact locations. Saves 8,126 of 175,293 attribute-requests (4.6%), about $150 of Bing searches over a full run if queries fall in proportion. Coordinates flagged inexact are still searched. The seed coordinates stay in the prompt to steer the search. See Accepted risks. |
| F30 | Full run in six country batches | `--batch N` (on `search` and `run`) searches one batch of `COUNTRY_BATCHES`. Ranking by how empty a baseline is did not separate countries: most are 85-95% blank on the core fields, and opening year, incoming waste and waste in place are blank for 97-100% of sites in every large country but Mexico (67%). So batches 1-2 are English-speaking, for SMEs to learn the review on familiar sources, and 3-5 follow the count of blank core fields (sites x share blank), about 2,000-2,300 sites each. Batch 6 is every unlisted country, so a country new to the database is never left out. On the 3 Oct 2026 seed the six cover all 12,122 searchable sites once each. |
| F31 | Flare and waste-type attributes; three methane volumes dropped | `bulk_waste_type` (enum: municipal solid waste, inert waste, others; unknown is NULL, not a value) is gap-filled for every facility, classified by the waste that makes up most of what a site receives; `has_flare` (boolean) and `flare_efficiency` (fraction 0-1, percentages converted) are gated on gas collection like the rest of GCCS, since a flare burns collected gas. None has an upstream column yet, so like `operator` they reach `resolved.csv` and review but not the standardized table. `gccs_ch4_generated_metric_tonnes`, `gccs_ch4_collected_metric_tonnes` and `gccs_ch4_flow_to_project_metric_tonnes` are no longer searched (`UNSEARCHED_ATTRIBUTES`) but stay readable from the seed and older cached responses. On the 3 Oct 2026 seed: +12,122 requests for `bulk_waste_type`, +424 for flares on the 212 sites with known gas collection, -636 dropped; net +11,910 (+7.1%). |
| F32 | Each run keeps the consolidation tables it searched | `internal_facility_id` (every output's `site_id`) is reassigned by each consolidation rebuild, so results cannot be tied back to facilities, or changes found, without the state a run searched. Seeding from the database first saves `consolidated_facility`, `value_resolution_ledger` and every `entity_linkage.crosswalk_*` table, whole, as gzipped COPY CSVs in one read-only REPEATABLE READ transaction, with a manifest of `consolidation_run_id`, row counts (from the database: values hold line breaks) and checksums. The crosswalk's `data_source` + `facility_id` is the key that survives a rebuild. The run stops if `consolidation_run_id` changes while it seeds. 7 s and 4.6 MB on the dev database. Diffing a later consolidation against it, to search only changed facilities, is a follow-up. |
| F33 | Transfer stations and recycling centres (WP-551) | `facility_type` offers `Transfer Station` and `Recycling Center`, both pending upstream: Transfer Station is in every `transformed.*` CHECK but not the enum type or `consolidated_facility`'s CHECK; Recycling Center is in none. The prompt's allowed list is built from the enum, so a regenerated `db_enums.py` reaches the agent without a code edit. A transfer station or recycling centre on a closed landfill is classified as the landfill, since the buried waste still emits. |
| F34 | One worklist (WP-550) | The Contradictions tab is gone: a "Not a Waste Facility" verdict, or any facility_type that differs from the baseline, is reviewed on the site's own `facility_type` row in Review_Queue. The closure cross-check moved into that row's `evidence_summary`. Separate tabs for overlapping purposes confused reviewers. |
| F35 | Newer evidence wins (WP-558) | Within a tier the newer `value_date` wins, ahead of corroboration. For `facility_status` only, a lower-tier source down to the promotion floor (Tier 3) may beat a better-tier source or the baseline when at least 3 years newer, always for review: a dated Tier 1 permit against recent Tier 3 news is the common case. `resolution_rule` states the dates. Re-arbitrating batch 1 changed 4 values (pass-1/pass-2 disagreements on gas-project fields). |
| F36 | Nothing is accepted automatically (source-matching plan, build step 3) | Every found value that fills an empty field, at any tier, or disagrees with ours from a Tier 1–3 source at least as credible as ours goes to the review queue: `Filled empty baseline`, `Overrides baseline` and `Conflict - needs review`. A value equal to ours (`Confirmed baseline`) keeps its evidence in `evidence.csv`, but is not queued and not loaded, so the search never becomes the credited source for a value nobody reviewed. `Not found` stays out. Such rows get `validation_status = Nothing to review`, and no row is signed `AI Agent`. `resolved.csv` is written header-only; ingestion #261 accepts that and reads SME decisions from the workbook. The tier floor and the Leads route are unchanged. The 1 km (later 0.5 km) "same place" coordinate rule is gone: a location equal to ours to comparison precision confirms it, and any other is reviewed. The standardized CSV, its `.load.sql` and Run_Config's `standardized_records` are deleted, since they were built before review and #261 replaces them; arbitrating a run again deletes the copies an earlier arbitration left in its folder, and keeps any in blob. PR #24 is folded in: a location is one `found_location` row valued `lat, lon`, and a correction can carry `corrected_value_date`. The pass-2 gas follow-up and `refresh-seed` read values awaiting review in `review_queue.csv`, so both still work, and a "Not a Waste Facility" verdict still reaches the next pass's seed. In batch 1, 2,932 values had been accepted without review, the 131 a map mirror won among them. Reverses Q15/Q30, Q19, Q28, F5 and F25, and makes Q24 and Q27 moot. **Reversed by F41:** Tier 1–2 fills of empty fields are approved automatically again, and `resolved.csv`, `evidence.csv` and the review queue give way to `found_values.csv`, Site_Review and `accepted_values.csv`. |
| F37 | Sources first, and a location is what each source states (source-matching plan, build step 4) | The agent reports each source with the facility it describes, as the source writes it (`facility_name_in_source`, `facility_name_english`, `stated_location`, `stated_location_kind`), and the values it gives. It no longer returns nothing unless sure of identity: it researches only this site but reports what each source says, and code decides. `found_latitude` and `found_longitude` are no longer asked for; the locate step reads each stated location into a point (parsed coordinates and grid references, geocoded addresses, cached in `source_locations.json`), and `found_location` is resolved from the usable ones, where today's gating would have asked for coordinates. The prompt gives our coordinates rounded to 2 decimals and no `formatted_address`. The 5 km gate reads the farthest usable source location, and a value whose winning source names a facility sharing no distinctive word with ours gets a researcher note, since a source with no location can't fail the gate. One reader converts responses cached attribute-first, so older runs still arbitrate, each value tiered by its own citation's labels. Mitigates the F29 accepted risk; supersedes the coordinate parts of Q34 and F5. **Its gate and note are replaced by F38.** Since F41 the agent again returns only sources about the site searched, `stated_location` is split into `stated_address` and `stated_coordinates`, and `found_location` is no longer a value. |
| F38 | Each source is filed under the site it is about, and reviewed with everything else filed there (source-matching plan, build step 5) | Arbitration matches each source to one of our sites (`match.py`), against every site in the run's seed, by where it places the facility, with its name as a check. Distance is to a site's approximate edge: the distance to its point less the radius of its area, capped at 2 km, as #225's `precise_v1` measures it. A usable location is coordinates, a grid reference, or a rooftop or street address. With one, exactly one site within 2 km takes it, searched or not; with several, the one its name strongly matches, else a tie under the site searched or the nearest, listed in `possible_duplicates.csv`; with none, the site searched if its name strongly matches within 5 km (25 km where our location is inexact), as a coordinate correction (so most of Brazil's coordinates-only results, about dumps more than 2 km from SINIR's municipality centre and named with fewer than two distinctive words, become new-facility candidates instead: open); otherwise it goes to `new_facility_candidates.csv`, grouped within 2 km. Without one, it moves to the one other site within 200 km that its name strongly matches, where it doesn't match the site searched, else stays with the site searched, flagged, naming any namesakes and other searches of the same page, all of which `corrected_site_id` offers. Names are scored by `facility_names.py`, copied from #225's and this repository's own since (matching is independent of entity linkage, as AI search rows join by the wastemap_id they carry), with generic words added (words for a site's state such as closed, former and disused; tip, refuse, depot, grounds, nuisance, lieu, enfouissement, technique, LET; the words of other kinds of site, such as "Resource Recovery Centre", "Integrated Waste Management Facility", France's ISDND and Mexico's "tiradero a cielo abierto"; and small words such as "for", "in" and "à"); strong is 0.8 or more on at least two shared distinctive words, counting a qualifier both names have, so "Merrick Landfill - North Bay" matches our North Bay Landfill. Our names from Global Plastic Watch are addresses looked up from its point, and can't be judged, as in #225. One exact page under one name is one source and a located one is matched once, unless the page gives that name to places more than 2 km apart, which are one source each; a citation of such a name with no location, or of a generic name, stays with its own search. Pages naming or placing 2 or more facilities, or from a regulator, registry or statistics publisher and found by 3 or more searches, are listed in `datasets_found.csv`, since a search reads only the entry it used. Only the run's selection (the countries it searched, and in the US or Brazil only the sites it searched) gets values; a match outside goes to `outside_run_matches.csv`, since #261 stops on a facility with values from two runs. A Tier 1-2 name or coordinates of the matched site still gate what is queued. "Not a Waste Facility" stays only with the site searched where it was offered, else goes to Leads; one placed far from every site of ours is never listed as a new facility, and is counted apart. Evidence is then pooled by matched site: one `resolve()` per (site, attribute), and per year for consolidation's `TIME_VARYING_ATTRIBUTE_COLUMNS`, a value's year being its `value_date`'s or the run's, the key #261 loads by, and by which Q8 caps a confirmation's evidence. The seed holds one row per site at its reference year, so a yearly baseline is ours for its own year, nothing for the reference year where our value was backfilled, and else our latest, noted. The Review_Queue gains `searched_site_id`, `match`, `facility_name_in_source`, `stated_location`, `location_basis` and the SME-editable `corrected_site_id` (a per-row dropdown of candidates), with a colour on `match`; every site column describes the matched site. `rejection_reason` gains "Wrong facility - another site in our database" and "New facility - not in our database", plain hyphens, keeping "Wrong facility". `collect-new-facilities` adds an SME's new facilities to the list. The gas follow-up unlocks by matched site within the selection. `name_yield` counts reasons by prefix, credits the search, and counts values filed under another site. Removed: the 5 km gate (Q34), a dropped map page's coordinates read for it, the other-facility note (F37), and, for a source-first response, the guard counting a point within 10 m of ours as copied (an attribute-first one came from a prompt with our full point, so there it stays); an address with no civic number and a part ending in a facility word ("Mapleward Road Landfill, Thunder Bay, ON") is a name, never geocoded. On the batch-1 replay: 85 sources located, 2 tied, 8 new, 91 moved by name, 4,650 citations with no location; 6,414 queue rows, none two for one key, 80 under a site other than the one searched. Replaces Q34 and the F37 gate and note. **Replaced by F41:** the agent decides whether a source is about the site searched, every source is filed under that site, and `match.py`, pooled review, `corrected_site_id`, the new rejection reasons and `collect-new-facilities` are gone. Per-year keys, `possible_duplicates.csv` (same page and name only) and `datasets_found.csv` stay. |
| F39 | The link check keeps each page's text, and the queue flags a source its page doesn't bear out | A page that loads is read from the same response its verdict comes from (25 MB, 60 s) and its text kept in `page_text/`, one gzip file per exact URL named by its `source_id`: HTML's visible text, a PDF's text layer (300 pages), every cell of a spreadsheet (`.xlsx`, `.xls`, `.csv`), Word `.docx` and plain text. `link_check.json` records the file, the kind of page, or why none was kept; a page checked before, or whose file has gone, is read again by the next check. Arbitration checks each quote and stated location against it offline (`on_page.py`), in plain form (no case, accents, invisible characters or punctuation; PDF line-break hyphens joined), and again with numbers whole, units apart, "%" as percent and road abbreviations written out; scripts without spaces match anywhere. Results: found as written (each part between ellipses; a coordinate to as many decimals or more, or a point within 250 m in any form; a grid reference without spaces), partly found (80% of the words and every number, or one coordinate of two), not found (also any quote with a figure the page lacks), not in the part read (a page read only in part; not flagged), or no page text (including a JavaScript shell; not flagged). Quotes under three words aren't checked, and of a stated coordinates-and-address pair the part the point was read from counts. A page read again only for its text keeps its verdict, and an interrupted read is retried. `evidence.csv` gains `quote_on_page` and `location_on_page`; the queue's `evidence_summary` gains a shaded CHECK note where the winning source's quote, or the location it counted by, is not or only partly on its page. Nothing is dropped or downgraded. `scripts/measure_missed_locations.py` counts pages stating coordinates or a grid reference within 5 km of a site that cited them, or a street address, that the agent didn't copy, with points 5-300 km away (other facilities in a register) and postcodes counted apart, to decide whether a page-reading agent is worth adding. The prompt asks for quotes word for word in the source's language. Adds pypdf and xlrd. |
| F40 | The run log records each site's model and tokens, and a run is priced | Every Responses API answer carries its usage, so the client adds up each site's tokens, every attempt and pass included like `web_searches`: `input_tokens`, `cached_input_tokens`, `output_tokens` (reasoning included, as billed) and `reasoning_tokens`, with the `model` that answered. A search prints its Bing queries, tokens and estimated cost at list prices, and Run_Config's `search_cost` gives the run's whole. Prices are in `costs.py`: OpenAI's October 2026 list (gpt-5.4-mini $0.75/$0.075/$4.50 per million input/cached/output, gpt-5.4 $2.50/$0.25/$15.00) and Bing's $14 per 1,000 queries, which batch 1's bill bore out. Prompted by the 10-site model comparison, whose token cost Azure's usage metrics didn't show. |
| F41 | The agent decides whether a source is about the site searched, Tier 1–2 fills are approved automatically, and SMEs decide site–source pairs ([approve-sources plan](plans/2026-10-21-approve-sources-site-by-site.md)) | We trust the agent to read values off a page; what a person has to check is whether the page is about our site. **Search:** batch 1's rule is back, reversing #31's "report sources about other facilities too": the agent returns only sources about the site searched, and an empty list, with the reason in `search_notes`, where it can't confirm it. Each source states `facility_name_in_source`, `facility_name_english`, `stated_address` and `stated_coordinates` as written; the last two replace F37's `stated_location` and `stated_location_kind`, and older responses are split by their kind labels (coordinates and grid references to `stated_coordinates`, street addresses and place descriptions to `stated_address`). A source's name and location only check the match and never replace ours, so `found_facility_name` and `found_location` are no longer asked for or loaded, and a coordinates-only country (Brazil) has nothing to ask. Where our name or exact coordinates came from a Tier 1–2 source, the prompt says they are already confirmed. **Filing:** every source is filed under the site searched. `match.py` is removed, and with it `outside_run_matches.csv`, rescue by name, ties and the street-level 2 km rule. **Locate:** each source's point (`source_coordinates`, `lat, lon`) comes from its stated coordinates, a converted grid reference, or its geocoded address; `coordinates_from` says which (stated, grid reference, address (building), address (street)) and `distance_km` how far it is from our site's point. **Sort:** a value's status is decided per site–source pair: the site searched, and one exact page under one facility name, compared without case, accents or punctuation, a blank name being one name. The pair takes its best-rated citation's tier. `found_values.csv`, one row per site, year, source and attribute, replaces `evidence.csv`, `resolved.csv`, `review_queue.csv` and `supplementary_leads.csv`. *Auto-approved:* a Tier 1–2 value filling an empty field, unless one of three exceptions sends its pair to SMEs: the same page and name are cited for two or more of our sites (names compared by their distinctive words for this, so "The Eastview Landfill" and "Eastview Landfill" are one; also listed in `possible_duplicates.csv` unless the name is blank, with a reason saying when the sites are too far apart to be one facility); the source's point is more than 5 km from ours (batch 1's check, now per source; coordinates too coarse to show, and a doubtful pair's coordinates and address, are still measured, allowing for their coarseness; with nothing readable on either side there is no check, so the value is approved, as in batch 1); or it gives a "Not a Waste Facility" verdict. *SME review:* Tier 3–5 fills, and the exceptions. *Not used*, with a reason: it confirms ours; it would change ours (only fills of empty fields load); a dead or missing link; unconvertible or unmappable; marked an excluded candidate by the agent itself; Not a Waste Facility at a site not offered the check; the agent's unverified leads. An empty field is our value for that site, attribute and year, left blank, with F38's per-year baselines; a value's year is its `value_date`'s (1950 to the run's year), else the run's. **Review:** SMEs decide each pair still to check on the workbook's `Site_Review` tab, which replaces Review_Queue and Leads: one row per pair, grouped by our site, flagged pairs first, with our site, the source, what it says of the facility, its flags (quote or location not found on the page, same page and name, more than 5 km, Not a Waste Facility, and an auto-approved source giving a different value for the same field, with which of the two would load) and what approving would load. The decision is Correct site, Different site (with `other_site_id`), New site or Junk, from a strict dropdown. `review_id` names a pair and is the same across arbitrations. **Accept:** `accept-reviews`, which replaces `collect-new-facilities`, reads the decisions back, loads the auto-approved pairs and the pairs SMEs approve (a Different site only where that site's field is empty, re-weighing values set aside only for our value at the site searched), picks one value per site, attribute and year (best tier, then newest, then most sources, then the agent's order), and writes `accepted_values.csv` for ingestion, `found_values.csv`'s `sme_decision` and `loaded`, and New site sources to `new_facility_candidates.csv`, which nothing else adds to now. It stops, naming each row, on a decision it can't read back, and warns, naming the row, of a Different site in another country, not searched by the run, or more than 5 km from where the source places the facility (the other site can be any site in the seed: F38's limit to the run's own sites went with `outside_run_matches.csv`); and arbitrating again empties `accepted_values.csv` to its header row (emptied, not deleted, so the push replaces blob's copy). `datasets_found.csv` counts the names and points a page gives itself and the searches citing it, instead of the sites matching put it under. #34's page checks become flags; #35's costs stay. On the 10-site tests: gpt-5.4 61 pairs, 23 auto-approved (51 values), 38 to SMEs, against 102 review rows before; mini 41 pairs, 19 auto-approved (51 values), 22 to SMEs, against 90. The plan counted 60 and 39 pairs: here a page cited under two spellings of one name is two pairs, and a pair is tiered by its best citation. Accepted risks: Tier 1–2 sources with no location are approved unchecked, as in batch 1; extraction errors load unseen (8% of gpt-5.4's and 11% of mini's values that would load were wrong); a Tier 1–2 page cited for one site only, with no usable location, gets through, like the Manitoba news release under Guelph in mini (a town-level geocode isn't used for any check); values the agent itself marks Inferred with Low confidence or Conflicting, or whose quote isn't on the cited page, auto-approve (10 of the 51 auto-approved values in each test); a pair takes its best citation's tier; and a tier comes from the agent's `source_type`, so a blog called an operator disclosure is Tier 1. For an attribute that isn't yearly, one value loads per site and attribute, and `accepted_values.csv`'s `year` is the winning value's own, for the record. **Reverses F36 and F38**; replaces F37's `stated_location` and its "code decides". |
| F11 | Tier 5 replaces the Unrated sentinel | An unclassifiable source now sits on the ordered scale at Tier 5 rather than out-of-band at 99. `Other` removed from `source_type`: 15 types, no catch-all. |
| F42 | Open burning searched, review layer only | `has_open_burning` (boolean, Yes/No/Unknown) is a gap-fill attribute asked of every site, at Carbon Mapper's request (10 November 2026): waste burned in the open at the site, set alight on purpose or burning in a fire in the dumped waste. One reported fire is a Yes, dated by the burning; No needs a source saying waste isn't burned there, and a ban isn't one; an incinerator, flare or gas engine doesn't count. Not yearly, so one value loads per site, the best tier first. Neither the upstream spec nor `consolidated_facility` has a column for it yet (RMI/waste_data_ingestion_pipeline#382 adds one), so it reaches `found_values.csv`, Site_Review and `accepted_values.csv` but not the standardized table. Not one of the values SMEs check row by row. The prompt grows by 541 characters (Thunder Bay's 20,483 to 21,024). |
| F43 | Owner searched, review layer only | `owner` (text) is a gap-fill attribute asked of every site, at Carbon Mapper's request (13 November 2026): the body a source says owns the facility, often the municipality or state a company runs it for, by its full name, and not the operator unless the source says it owns the site too. Handled as `operator` is: two spellings of one name are one value (`facility_names.same_operator`), and one the agent marked Inferred or Conflicting is checked on its own Site_Review row whatever its tier (`DOUBTED_CHECKED_ATTRIBUTES`). No upstream or `consolidated_facility` column yet (RMI/waste_data_ingestion_pipeline#382 adds one), so it reaches `accepted_values.csv` but not the standardized table. With F42, the prompt grows by 1,022 characters (Thunder Bay's 20,483 to 21,505). |
| F44 | Batch 4 (Germany, Russia, Turkey) is ready to search | **Seed:** the database renamed `gccs_ch4_percent` and the composition `*_percent_by_weight` columns to `*_ratio`, so the seed reads the new names, and it reads `operator`, `has_flare` and `flare_efficiency`, which `consolidated_facility` now has: a site whose operator or flare is recorded isn't asked for it, and a found one has a standardized column to load into (F19 and F31's "review layer only" no longer hold for these three). The vendored spec is re-synced. **Names:** generic, survey-note, street and mining names in OSM's Russian, German and Turkish data are skipped (187 more sites in batch 4). **Not municipal:** sites typed Non-Municipal Waste Landfill or Not a Waste Facility, by our seed or by ingestion #379's reviewers (`data/not_municipal_sites.csv`), are skipped. **Units:** Russian and Turkish units, German, Russian and Turkish magnitudes, units in Cyrillic, and unambiguous thousands groups are read; the prompt asks for plain digits. |
| F45 | A cached town is used only at the site's own point | `data/geocode_cache.jsonl` holds each site's municipality and state, found by site id first. Batches 1 to 3 cached them under the old site ids, and batch 4's seed uses WasteMAP ids, which reuse the same numbers, so 28 batch 4 sites (27 German, 1 Russian) were searched with another site's town in their prompt, 7882 Kahlenberg's being Tanlajás, San Luis Potosí. The agents mostly noticed, but Site_Review flagged their sources as in another municipality. A place cached under the site's id is now used only if it was looked up within 1 km of the site (a record with no point, or an unreadable one, isn't, unless the site has no point either); otherwise the one at its point is, or Nominatim is asked. The 28 were looked up again and searched again (their first responses are in the run's `wrong_place_responses/`). Batch 4's run also showed Megagramm, the written-out Mg, and a model's mixed-script "тонnes" not read as tonnes; both are now. |
| F46 | Batch 5 (China, France, Italy, Poland, Spain, Indonesia) is ready to search | **Names:** the generic check knew English, Spanish, German and Russian words, but most French names and a third of Poland's and Spain's reach us untranslated, and translations bring their own kind words ("Landfill for non-hazardous waste", "Municipal Waste Management Plant"). It now knows French, Italian, Catalan, Polish and Indonesian words for a waste site and their acronyms (ISDND, CET, CSDU, PSZOK, TPA), kind, state and joining words in both, and company forms with their dots (Sp. z o.o., S.p.A.); a French or Italian elided article comes off its word ("d'enfouissement"). French terril and Polish hałda and zwałowisko are mining features, "Confidential" is no name, and a name made only of a site's state ("Closed in 1992") is not a name. 177 more batch 5 sites are skipped on the 16 November seed (generic label 124, mining feature 49, no name 2, not a name 2; 3 generic labels became mining features), and 84 in other batches: 64 in the last, 29 of them outside Brazil and the US, which aren't searched, and 20 in batches 1, 3 and 4, already searched. Directions, places and a bare SA, SPA or Ltd stay names. **Units:** Polish (Mg/rok, tys., mln, tona's forms, hektarów, metrów kwadratowych, na dobę, rocznie), Chinese (吨, 万 and 亿, 公顷, 亩 as a fifteenth of a hectare, 平方米, /日 and /年), Indonesian (ribu, juta, ton/hari, per tahun, meter persegi), Italian shorthand (tonn., metri quadri, mq, mc, mln) and Catalan (tones/any, hectàrees, metres quadrats). **Spanish-only search:** an EU country's Spanish-language sites, Spain's 207, search in English as well, as other languages do: only Mexico was measured, and EU documents and registers about Spain's landfills are often in English. Mexico and Latin America keep the rule. Batch 5's practice run should count Spain's English pages. **Count:** 1,038 sites on the 16 November seed, 160 of them 20 ha or more for a Sol pass. |
| F47 | An SME can say a page is about another facility without finding which of ours | F41 had a Different site name the other site in `other_site_id`, and `accept-reviews` stopped on one without it, on the view that loading a pair's values under the wrong site is worse than stopping. Batch 3's reviewers marked 45 pages (32 Mexican sites) Different site and left every id blank, so batch 3's 975 Correct site pages couldn't load either. Their notes say the page isn't, or can't be shown to be, about our site, which is what we need to know; finding which of ours it is about is extra work we never meant to ask for (Hugh, 4 December). **Now** `other_site_id` is optional: with it, nothing changes; without, nothing of the pair loads, `found_values.csv`'s `sme_decision` is `Different site`, `name_yield` counts it as the wrong facility, the command counts such decisions apart, and a page row checking its one value doesn't make that value Correct. On new workbooks the instructions say the id is optional and the page's ↳ rows grey out, as under Junk and New site. Batch 4's published workbook keeps its old instructions, which ask for the id. Behind those 45 rows was one more: a ↳ row's Correct site, copied down from its page (batch 3's row 13), is now read as Correct. With both, batch 3's decisions load 1,178 values at 506 sites (on its legacy ids, which still need re-keying to WasteMAP's). |
| F48 | Batch 5's towns are looked up reliably and named by the town | **Naming:** `nominatim_place` meant to keep the smallest local-government name but read Nominatim's `municipality` first, which in Italy is a union of communes and in Poland a gmina: of the 963 places looked up for batch 5 on 7 December, 86 were gminas, 21 an Italian "Unione" and 8 a "Comunità". That name went into the prompt ("Unione Terre di Pianura" for Baricella), grouped every site in the union as one town for the same-town flag and the prompt's identity rule, and flagged pages naming the town as in another municipality (Sulnówko against gmina Świecie). A city, town or village now comes first, then `municipality`, then `county` (Mexico's municipio). Places cached before keep their names; batch 5's were looked up again. **Retries:** OpenStreetMap's CDN answers a client it finds too busy with a 629 HTML page, which requests doesn't raise, so it was read as JSON and stopped the town fill after 414 places; a 629, a 5xx or an answer that isn't JSON now waits and tries again like a 429. The block came from the practice search's address lookups overlapping the fill, so the README says to search nothing while it runs. **Practice:** 50 sites, $11.62: 46 gave 130 pages, one in English (Indonesia), none of Spain's 34; but Terra wrote 1 English and 2 coordinate queries in Spain's 100, so Spain stays as F46 left it. |
| F49 | Batches 2 and 6, the last two, are ready to search | **Names:** batch 6's names come in about thirty languages, and the generic check knew nine. It now knows the words for a landfill, a dump and waste, and for what a site takes, its state and who runs it, in Romanian, Bulgarian (in either alphabet), South Slavic, Slovenian, Ukrainian, Czech, Slovak, Hungarian, Finnish, Swedish, Danish, Norwegian, Dutch, Portuguese, Lithuanian, Latvian, Estonian, Greek, Albanian and Malay, and the Andean botadero; a word ending in one for a landfill is one ("Reststoffdeponie"), but not across a hyphen ("PWA-Betriebsdeponie"); and three translations that turned a dump into an everyday thing ("Trash can", "General dispenser"). English translations' own kind words ("ramp", from Romanian rampă; "rural", "technical", "disused", "station", "transfer", "park") and company forms that can't be initials (d.o.o., s.r.o., GmbH, Kft.) count as kind. Mining: a colliery's discard dump, heap leaching, Romanian haldă and zgură, Czech and Slovak odval, Hungarian meddőhányó, the relave of Chile, Peru and Bolivia, and English mining words in the original too ("Slag Dump", translated "Battle Dump"). "Owned by ...", an OSM owner tag, is not a name. On the 23 October seed batch 2 searches 127 (17 South African mine dumps fewer) and batch 6 1,317 (63 fewer). **Numbers:** an unknown magnitude word was dropped silently, so India's lakh and crore are read, and the thousands, millions and billions of the batch 6 languages (Czech and Slovak "mil." with its dot is a million, Spanish "mil" a thousand). **Units:** India's TPD, TPA, MT, MTPA and kt; the tonnes, hectares, square and cubic metres and time words of the same languages, and Arabic, Persian, Japanese, Korean and Taiwan's; Bulgarian декар and Greek στρέμμα as decares. Text is recomposed after its accents come off, since that split Korean syllables. **Quotes:** the agent adds quoted_evidence_english, an English translation of a quote not in English, kept as found_values.csv's quote_english and shown under the quote in Site_Review's evidence (Hugh, 21 December 2026). The quote itself stays as the page writes it, to be checked against it. |
| F50 | Batches 2 and 6 read dev's 15 December rebuild, and search in the right language | **Seed:** dev was rebuilt on 15 December 2026 as one precise_v1 run (bfd7b265, linkage 84b354aa), the strategy Climate TRACE has read since 6 November, and its ID registry was built afresh: ids up to 18890 kept their sites and every id above went to another. The legacy_replica_v1 run batches 4 and 5 read is gone, so a seed now defaults to precise_v1, and batches 2 and 6 read bfd7b265 rather than the 23 October seed, which would key 11 of batch 2's sites and 593 of batch 6's to the wrong ones. Batches 4 and 5's results keep their old ids, about 1,000 of them above 18890, and need re-keying before ingestion loads them. The new seed's owner and has_open_burning columns are empty, so every site is still asked for both. **Names:** the rebuild's new sites bring a survey note ("geometry is estimated from imagery."), Belgium's "Décharge" translated "Discharge", and generic labels ("Mineral landfill", "Chemical waste landfill", "Deșeuri chimice", "Depozit temporar deșeuri", "Settling tanks", "Bassin Margine", a bare "Ecocentro"), and the batch 6 practice sample's draw brought more: state notes ("Closed for rehabilitation"), one-word labels ("GLAVNA", Serbian for main; "XYTA", ΧΥΤΑ in Latin letters; "PREDIO"; "Altstoffsammelzentrum") and mine and industrial features ("Primary leaching", "Roaster", "ІнГОК", a mine shaft, a phosphogypsum heap, a tar pit, a dredged-sludge depot, a slag yard). 2 batch 2 sites and 37 batch 6 sites are skipped; "sandpit" is skipped only alone, since landfills fill sandpits and are named after them. Of the finished batches only batch 1's site named "disused" changes class. **Language:** translation tagged each name with its country's main language (get_country_languages, in the ingestion repo), not the name's own: every Indian OSM site is 'hi', in Kerala and Tamil Nadu too, every South African one 'af', Wallonia's French names 'nl' and Switzerland's French ones 'de'. The prompt told the agent the name came from a source in that language and to search in it first. Batches 1 and 2's countries now search in English and their prompts leave the tag out unless the name has an original spelling, and elsewhere the prompt no longer says a name came from a source written in the tagged language: it says the tag is the country's, and to search in the language of the name and its town where that differs. |

### Accepted risks

- **No identity check where name and coordinates are both trusted (F29).** *Mitigated by F37 and
  F38, and since F41 by the agent's own check and the 5 km check:* every source states where it
  puts the facility, the agent returns only sources about the site searched, and a Tier 1–2 source
  placing it more than 5 km from ours goes to SMEs. A source with no location is not checked (an
  F41 risk). Before F37: those 4,063 sites
  are the same ones whose name F18 already skips, so neither is searched and the Q34 gate has
  no found coordinates to measure. A search that researched the wrong facility - the pilot's
  site 2695 resolved 238.6 km away - would reach the SME with no identity warning. Accepted by decision to cut
  cost; revisit if SME review of batch results finds values belonging to another facility.
- **`landfill` → `Sanitary Landfill` (Q26).** *Status after 10 sites: not yet triggered.* The
  agent returned exact enum values on every one of the 12 `facility_type` claims, so the generic
  fallback never fired and no mapping was needed. The risk below stands but is unrealized.
  `Sanitary Landfill` carries MCF = 1.0 in the seed
  (12,623 of 12,626 rows) — the maximum methane correction factor — and 68% of those rows have gas
  collection. The corpus base rate favouring Sanitary Landfill is a US artifact: USA is 19,074
  sanitary to 1 dumpsite, while NGA and PHL have **zero** sanitary landfills and only dumpsites.
  A generic one-word `landfill` will therefore be classified as an engineered facility in exactly
  the countries where that is least likely. Accepted by decision; revisit if modeled emissions in
  non-US countries look high.
- **Year semantics (Q24).** *Closed by F36.* A value dated 2008 could sit in a record stamped
  `year = 2026`, which the spec says should not happen. This repository no longer builds
  standardized records, so it stamps none. Ingestion #261 builds them from reviewed values. Since
  F41 each value in `found_values.csv` has its `year` (its `value_date`'s, else the run's), and
  `accepted_values.csv` holds one value per site, attribute and year for a yearly attribute.
- **Gap-fill makes Q6 mostly latent (Q29).** Because filled fields are never queried, the
  relative-credibility arbitration rarely fires. Wrong values already in the seed will not be
  challenged. Running verification mode on NGA+PHL (198 sites, ~3h) would exercise it cheaply.

### Why credibility had to become attribute-dependent (Q33)

The first 10-site run exposed a flaw in the original rubric. **14 of 15 coordinate sources were
Tier 4** (`map or coordinate directory`, `wiki or aggregator`), because coordinates live on
gazetteers by nature. Consequences:

- `found_latitude` and `found_longitude` promoted **0 / 10** times.
- `distance_to_original_coordinates_km` **never computed** — it needs both to resolve.
- 8 fills auto-validated with **no identity confirmation at all**, which is exactly what the Q30
  auto-validation rule depends on.

A coordinate directory is a poor source for operational metadata and a purpose-built one for a
location. So `(attribute, source_type)` pairs can override the tier, narrowly: coordinates from a
coordinate directory are Tier 3 — promotable, able to confirm a baseline, never able to override it
silently. Wikis are not gazetteers and stay Tier 4 even for coordinates.

Measured effect on the same cached responses, re-arbitrated at zero cost:

| | Before | After |
|---|---|---|
| `Insufficient credibility` | 16 | **6** |
| `Confirmed baseline` | 0 | **3** |
| `Calculated` (distance) | 0 | **5** |
| Review queue | 33 | 32 |

### The identity gate (Q34)

With distance computable, it immediately caught a real error: site 2695 "Barangay Cauayan Dumpsite"
resolved to coordinates **238.6 km** from its seed location — the agent had researched a different
facility — while its two Tier 1 fills sat auto-validated. The other four distances were
0.003–0.195 km.

Tier cannot detect a credible source describing the wrong facility; distance can. So found
coordinates more than **5 km** from the seed now withdraw auto-validation for every row of that
site and stamp the reason into `researcher_notes`. The threshold is a judgment call — a landfill
footprint spans at most a couple of km and seed coordinates are polygon centroids — and is a single
constant, `IDENTITY_DISTANCE_KM_THRESHOLD`. Since F36 nothing is auto-validated, so only the note
remains. Since F37 the distance is to the farthest of the site's sources whose stated location is
usable, rather than to the resolved found coordinates. **Replaced by F38:** each source is filed
under the site it is about, by where it places the facility, so a credible source about another
landfill is reviewed as that landfill's, and the gate is gone. **F41 brings it back per source:**
the agent decides whether a source is about the site searched, and a Tier 1–2 source placing the
facility more than 5 km from our point goes to an SME instead of being approved automatically.

### Pilot feedback, applied

Review queue fell **32 → 20 rows (-38%)** on the same cached responses, at no API cost.

| | Before | After |
|---|---|---|
| Review queue | 32 | **20** |
| `Filled empty baseline` | 20 | 20 (14 now queued, 6 auto-validated) |
| `Conflict - needs review` | 9 | **3** |
| `Conflict - lower credibility` → leads | 0 | **6** |
| Coordinate rows in queue | 8 | **2** |

The two coordinate rows left are site 2695's, 238 km out. Six coordinate differences of
0.011–0.183 km now auto-validate as the same place.

**F1 reverses part of Q3 deliberately.** The credibility floor no longer applies when the baseline
is empty — a Tier 4 value beats no value. Tier still governs whether a human sees it, so Tier 4
fills land in the queue rather than being auto-validated. The floor still applies the moment a
baseline value exists.

**F2 leaves equal-tier conflicts in review.** The feedback specified better → review and worse →
leads, but not equal. Equal credibility has no automatic winner and discarding it would lose real
signal — it is the case that motivated raising `mexico_inegi_2016` to Tier 1 in Q7 — so equal-tier
conflicts stay in the queue.

**F4 cannot be validated from cache.** It changes the prompt, so its effect only appears on a fresh
search. Note also that `closing_year` *was* already being requested for every pilot site including
Subic and Barangay Cauayan; the agent searched and returned nothing. F4 pushes harder rather than
adding a missing attribute. Upfront emphasis fires for 2 of the 10 pilot sites (2056 via baseline
status, 2695 via "(Closed)" in the name); the rest rely on the in-pass rule that discovering
closure obliges a closing-year search.

### The widened attribute set activated the latent unit conversions (F6)

Section 10.2 flagged five spec conversions as missing but unreachable while scope stayed at 8
attributes. Adding the GCCS and depth attributes made all five reachable, so they are now
implemented and tested:

| Spec conversion | Implementation |
|---|---|
| feet → meters (×0.3048) | `convert_length_value`, plus yards |
| ft³ CH₄ → kg CH₄ (×0.0192) | `convert_ch4_volume` |
| m³ CH₄ → kg CH₄ (0.679 kg/m³) | `convert_ch4_volume` |
| MMCFD → t CH₄/year | `convert_ch4_volume`; verified against the spec formula |
| Fractions 0–1, not percent | `convert_fraction_value` for `gccs_collection_efficiency` |

Three things that needed care:

- **MMCFD hid its own time denominator.** `mmcfd` does not match a `/day` pattern, so the spec's
  ×365 was silently skipped and results came out 365× too small. Gas-flow abbreviations
  (`mmcfd`, `mcfd`, `scfd`, `scfm`) are now split into volume scale plus time denominator before
  annualization. A test pins the result to the spec's own formula.
- **A landfill-gas volume is not a methane volume.** The spec's MMCFD formula takes a methane
  fraction as an input. When a source reports raw landfill gas without one, conversion is
  *refused* with a warning rather than assuming a fraction and fabricating a number.
- **Spec ranges are now enforced.** `ATTRIBUTE_RANGES` rejects depth ≤ 0, negative masses, and
  efficiency outside 0–1 as non-promotable, so an out-of-range value cannot reach a spec column.

Cost note: the prompt grew from ~6.8k to ~10.1k characters for a site with an entirely empty
baseline. Gap-fill still keeps it smaller for facilities that already have data.

### GCCS attributes are gated on gas collection (F7/F8)

Measured on the pilot: the GCCS quantities returned **0 values from 100+ requests**. The seed
explains why — the facilities that have gas capture mostly already have the numbers:

| | |
|---|---|
| Facilities with gas collection | 1,221 |
| …already carrying the GCCS quantities (GHGRP / LMOP) | 1,007 (82%) |
| **Real addressable gap** | **214** |
| `has_landfill_gas_collection = FALSE` | 3,614 |
| unknown | 10,702 |

GCCS attributes are therefore requested only where gas collection is **known present**.

| Gate | Attribute-requests across the seed |
|---|---|
| None (all 20 attributes) | 271,983 |
| Skip only where explicitly FALSE | 251,945 |
| **Skip unless TRUE (current)** | **177,031** (−35%) |

### Nothing is dropped, only deferred (F8)

`has_landfill_gas_collection` is itself a gap-filled attribute, so the unknown-status facilities
are not abandoned. `refresh-seed` merges a run's promoted values back into the seed and the next
`search` pass picks up what pass 1 unlocked:

```bash
uv run waste-ai-search search      --run-id pass1
uv run waste-ai-search arbitrate   --run-id pass1
uv run waste-ai-search refresh-seed --run-id pass1        # -> refreshed_seed.csv
uv run waste-ai-search search      --run-id pass2 --input-csv .../refreshed_seed.csv
```

Demonstrated on `pilot10_v2`: 7 facilities updated, 20 values merged, **1 gas collection system
discovered**. Site 2062 (Olushosun) asked 10 attributes on pass 1 with **0** GCCS because its
collection status was unknown; pass 1 established it as TRUE, and pass 2 asks 13 attributes
**including all 7 GCCS**, while dropping the 4 it already answered.

Two rules keep the loop honest:

- **Only promoted values merge.** `Conflict - needs review` and `Conflict - lower credibility`
  rows are excluded — a value still awaiting a human must not quietly become baseline.
- **Merged values keep their own tier.** `ai_filled_fields` records `field@Tier N`, and
  arbitration tiers an AI-filled baseline by the source that supplied it rather than by the seed's
  datasets. Without this, a Tier 3 value filled on pass 1 would be defended on pass 2 as though it
  came from the seed's Tier 1 registries, and a genuine Tier 1 correction would be misjudged.

Identity findings are **not** merged unless `--merge-identity` is passed: overwriting seed
coordinates changes what the distance-based identity gate (Q34) is measuring against.

> **Superseded in part by F41** (the approve-sources plan). `refresh-seed` now reads
> `found_values.csv`, and merges the fills of empty fields that are auto-approved or waiting on an
> SME, one per site and attribute (the newest year's, picked by tier first), so "only promoted values
> merge" no longer holds: a value still awaiting an SME can become the next pass's baseline. A
> source's name or location never replaces ours, so there are no identity findings to merge, and
> `--merge-identity` is gone. Merged values still keep their own tier.

### Search-tool failure is not "no data found" (F9/F10)

The Foundry agent's own web-search tool fails transiently. It arrives as a **successful API call
returning valid JSON** whose `search_notes` say the tool broke — so `foundry_client`'s
`max_retries=3` never fired, because there was no exception, and the run log recorded "Succeeded".
"Could not search" was indistinguishable from "searched and this facility is undocumented", and
only the first is worth retrying.

Observed across the session:

| run | tool failures | returned data |
|---|---|---|
| pilot10_v2 | 0 | 8/10 |
| pilot10_v3 | 2 | 2/10 |
| pilot10_v4 | 2 | 2/10 |
| pilot10_v5 (first pass) | **6** | 2/10 |
| pilot10_v5 (after retries) | **0** | 4/10 |

**It is transient and retry resolves it.** All 6 failing sites in v5 recovered, one needing two
attempts. So the search phase now detects the reported failure and retries the site itself
(2 attempts since WP-545, 20s apart, `--search-tool-retries`). Persistent failures are recorded with a distinct
status, listed in `sites_to_retry.csv`, and printed with a ready-made retry command.

Two related fixes this exposed:

- **The run log was not cumulative.** `run_search` rewrote `foundry_run_log.csv` with only the
  sites touched in that invocation, so retrying 1 site destroyed the other 9 rows — verified: the
  v5 log held 1 row where it should have held 10. It now merges, newest row per site wins. This
  matters most for the multi-day resumable run the scale-up needs.
- **A failed unit conversion could still be promoted.** A conversion that fails returns the value
  untouched in its *original* unit. Site 2114 reported `waste_in_place = 30000 "tons"`; the
  converter correctly refused to convert ambiguous tons, and the value was promoted anyway into a
  column named `metric_tonnes` — a 10% error if the source meant short tons. Any failed conversion
  now blocks promotion.

### Tier 5 closes the scale (F11)

Unclassifiable sources were previously held out-of-band as `Unrated = 99`. That worked for gating,
because every threshold is an upper bound, but it broke everything ordinal:

- `credibility_margin` had to be suppressed whenever either side was unrated, because
  `99 - 1 = 98` is not a credibility difference. Margins are now always computable.
- Comparisons needed a special case that was easy to forget when adding a rule.
- "Unrated" read like a missing value rather than a judgement, when in fact it *is* a
  judgement: we looked at the source and could not establish what it was.

Tier 5 is now part of one ordered 1–5 scale. Gating behaviour is unchanged — Tier 5 is above every
threshold, so it never auto-promotes against an existing value, never overrides, and never
auto-validates — but it does fill an empty baseline (F1) and lands in the review queue.

Measured on `pilot10_v5`: 6 of 20 evidence rows are Tier 5, **all** from `source_type: "Other"`.
So `Other` was removed from the vocabulary entirely — there is no catch-all. The 15 remaining
types all carry a real tier, and anything unrecognized or missing falls to Tier 5 with a rule that
says which case it was. The prompt tells the agent what to do instead of guessing: if no listed
type fits, the finding goes to `unverified_leads`. The scale is also surfaced in the workbook's
Definitions sheet so reviewers can see what a tier means.

Real margins from that run: `-4` (Tier 5 evidence against a Tier 1 baseline), `-2`, `0`, `+1`
(Tier 3 evidence beating a Tier 4 baseline) — all previously blank or meaningless.

### Module layout

```
run_context.py   config, paths, cached-response IO, agent client   <- neither phase
   |                                                                  depends on the other
   +-- search.py      phase 1: network, costs money, resumable
   +-- arbitrate.py   phase 2: pure, offline, free to re-run
```

Supporting modules: `credibility.py` (tier rubric), `arbitration.py` (resolve one attribute),
`seed_refresh.py` (two-pass loop),
`unit_converter.py`, `prompt_builder.py`, `schema.py`, `workbook_io.py`, `seed_source.py`,
`db.py` / `db_enums.py`, `geocoder.py`, `pilot_selector.py`, `input_loader.py`,
`foundry_client.py`.

Tests mirror the split: `test_search.py` and `test_arbitrate.py`.

### What each output is for

| File | Grain | Who reads it |
|---|---|---|
| `<run>_review.xlsx` → **Site_Review** | One row per site–source pair still to check: Tier 3–5, or Tier 1–2 with an exception, grouped by our site (F41) | **The SME. This is the worklist.** `accept-reviews` reads the decisions from it. |
| `found_values.csv` | One row per site, year, source and attribute, with its status: auto-approved, SME review or not used (F41) | Anyone asking why a value was or wasn't loaded |
| `accepted_values.csv` | One value per site, attribute and, for a yearly attribute, year, written by `accept-reviews` (F41) | Ingestion (#261); batch 1's is converted from its own files (`scripts/convert_batch1_to_accepted_values.py`) |
| `sources.csv` | One row per unique URL | Source audit, tier drift monitoring |
| `sites_to_retry.csv` | Sites whose search tool failed | Re-run these; not "no data" |
| `new_facility_candidates.csv` | One row per source SMEs mark New site (F41) | The ingestion team |
| `possible_duplicates.csv` | One row per pair of our sites whose searches cited the same page under the same name (F41) | The ingestion team, for entity linkage (#225) |
| `datasets_found.csv` | One row per page naming or placing 2 or more facilities, or from a publisher of datasets and found by 3 or more searches (F38, F41) | The ingestion team, to load as a source |

`evidence.csv`, `resolved.csv`, `review_queue.csv`, `supplementary_leads.csv` and
`outside_run_matches.csv` are gone since F41; `found_values.csv` holds what the first four held.
Before F41, the queue held every value the search found for an empty field, whatever its tier, and
every disagreement with ours from a Tier 1–3 source at least as credible as ours (F2, F36); weaker
disagreements went to Leads, and `resolved.csv` held none. (Under F25 the two were disjoint: a row
went to `resolved.csv` only if it was auto-validated, signed `reviewer = "AI Agent"`, and to the
queue only if it needed review — on `pilot10_v5`, 122 of 136 rows were signed by the agent. Before
F25, `resolved.csv` held every facility x attribute searched.)

### Country scope (F14)

Two cost rules, both one-line edits in `schema.py`:

- **`DEFAULT_EXCLUDED_ISO3 = {"USA"}`** — 3,145 facilities, 20% of the corpus, already Tier 1
  covered by `usa_ghgrp_2026` and `lmop_2024`. Searching them mostly manufactures equal-tier
  conflicts for human review rather than new data.
- **`COORDINATES_ONLY_ISO3 = {"BRA"}`** — `found_latitude` and `found_longitude` only, **and only
  where `is_location_exact` is FALSE.** Brazil's other attributes are government-sourced, so a web
  search should not overwrite them. `is_location_exact` is TRUE for all 303 Brazilian facilities
  today (all 15,537 corpus-wide), so the rule currently matches **nothing** and all 303 are
  skipped. It is a default now so inexact-location facilities are scoped correctly on arrival
  rather than needing to be remembered later. Unknown is not inexact: only an explicit FALSE asks.
  *Since F41* a location is no longer asked for and a source's coordinates never replace ours, so
  a coordinates-only site has nothing to ask and is not searched, even when Brazil is asked for.

The exclusion is a *default*, not a prohibition: naming the country in `--iso3`, listing
`--site-ids`, or passing `--include-excluded-countries` all override it, because asking for USA
and silently getting nothing back would be worse than useless. The run prints how many sites it
dropped and why.

Coordinates-only returns **before** the gap-fill and GCCS logic, so a Brazilian facility with gas
collection and a dozen empty fields still gets exactly two attributes.

A site with no requestable attributes left is dropped from selection rather than queried for
nothing — country scope is what can empty a site entirely.

| Scope | Sites | Attribute-requests | Serial runtime |
|---|---|---|---|
| No rules at all | 15,537 | 341,814 | — |
| Gap-fill + GCCS gate | 15,537 | 197,110 | 8.0 days |
| **+ country rules (default)** | **12,089** | **166,804** | **6.3 days** |

### `area` and `has_biocover` (F13)

`waste_depth_meters` was already in the search set, added with the GCCS batch. The two genuinely
new attributes:

**`area`** activated the last two unimplemented spec conversions — square feet (x0.092903) and
acres (x4046.856) — plus hectares and square kilometres, which the spec's table omits but which is
how most non-US sources report a footprint. Range-checked above zero. 10,995 facilities already
have an area, so gap-fill asks only the remaining **4,542**.

**`has_biocover`** is a **44th column that the standardized spec does not yet define.** It is
placed next to `has_cover` and `cover_types` because that is where it belongs semantically — but if
the real DDL appends it at the end instead, `STANDARDIZED_FACILITY_COLUMNS` must be reordered to
match or a positional load will misalign every column after it. A test pins the position so the
change is deliberate.

Two consequences worth recording:

- **The seed no longer derives `has_biocover` from `cover_types`.** It used to, back when Q22
  dropped it as a search target. Keeping that derivation would have suppressed the search for the
  **3,205 facilities** with any cover data, and passed our own inference off as a source-backed
  baseline with no ledger provenance to tier it honestly. The consolidated table has no such
  column, so the baseline is always empty and the attribute is always searched — all 15,537.
- **`has_biocover` and `cover_types` describe the same physical cover**, and are searched
  independently, so they can contradict each other. A `TRUE` biocover with no organic cover type,
  or `FALSE` with one, raises a parse warning naming both values. It is surfaced rather than
  auto-corrected: which of the two is wrong depends on the sources, and the reviewer has both rows.

The prompt states explicitly that plain soil, clay or sand cover is **not** a biocover, because the
obvious failure mode is answering `TRUE` for any cover at all.

### Baseline credibility is per attribute, not per facility (F12)

`contributing_data_sources` is a composite: `usa_ghgrp_2026 + osm_2022` for one facility, tiered by
the **best** of everything the facility draws on. That over-credits individual values — an
`osm_2022` site name inherits the Tier 1 standing of a GHGRP filing on the same facility, and a
regulator correcting that name deadlocks at equal credibility instead of winning.

`consolidation.value_resolution_ledger` records the winning source **per attribute**:
304,448 rows keyed `(internal_facility_id, year, column_name)`, unique, covering all 15,537
facilities, with the same 9 dataset tokens the tier map already knows.

Joining needs both of the ledger's grains:

| `resolution_granularity` | Key | Attributes |
|---|---|---|
| `facility` (`year IS NULL`) | facility + column | name, coordinates, type, opening/closing year, `has_cover`, `has_landfill_gas_collection`, `gccs_collection_efficiency` |
| `facility_year` | facility + year + column | status, tonnages, depth, cover types, GCCS quantities and project fields |

For a year-varying attribute the year must be **the year the seed fold actually took the value
from** — the backfill year when the reference year was empty, not `reference_year`. The seed already
records that in `backfilled_fields`, so the join uses it.

Measured on the full seed: **84,736 baseline values, 100% resolved to a per-attribute source, zero
misses**, and every value on a multi-source facility resolved to a token inside its own composite.
**252 values (0.3%) get a truer, weaker tier** — all Tier 1 → Tier 3, `waste_atlas` data that the
composite was defending with a registry's reputation. Small, but those are precisely the cases that
would have blocked a legitimate correction.

Precedence, most specific first:

1. a value a previous AI pass supplied, tiered by the source that supplied it (`ai_filled_fields`)
2. the ledger's per-attribute dataset (`attribute_sources`)
3. the facility composite — now only a fallback, and recorded as such in the note

Because arbitration is offline, the provenance is baked into the seed at generation time as
`attribute_sources` (`attribute@dataset` pairs, the same shape as `backfilled_fields`), not queried
during arbitration.

`baseline_source` replaces `baseline_source_datasets` in `resolved.csv` and is added to the review
queue. Both `baseline_source` and `baseline_tier` are left blank when the baseline is empty: a tier
on a field with no value is a claim about something that does not exist, and the fill path does not
consult it.

### Identity is always requested

Gap-fill scopes *metadata*, not identity. `found_facility_name`, `found_latitude` and `found_longitude`
are requested for every site even though the seed already has them, because they are the only
evidence that the agent researched the right facility. Auto-validating a Tier 1–2 fill (Q30) is
only defensible if identity is confirmed — a genuine regulator document about a neighbouring
landfill is the failure mode tier cannot detect. (F36 stopped auto-validating anything; F38 files
such a document under the landfill it describes; F41 approves Tier 1–2 fills again, with the agent
confirming identity and a per-source 5 km check.)

**Superseded in part by F37:** a location is no longer a value the agent returns. `found_location` is requested under the same gating and read from where each source states the facility is.

**Superseded in part by F18 (WP-531):** `found_facility_name` is no longer requested where the seed's name came from a Tier 1–2 source. Coordinates remain requested for every facility, so the Q34 identity gate is unaffected; what changes is that those facilities' identity rests on coordinates alone.

**Reversed by F41:** nothing about identity is requested. The agent itself confirms that each source is about the site searched, as batch 1's prompt had it, and each source states the name, address and coordinates it gives. Those only check the match: a Tier 1–2 source placing the facility more than 5 km from ours, or cited under the same page and name for another of our sites, goes to an SME rather than being approved automatically. They never replace our name or location.

