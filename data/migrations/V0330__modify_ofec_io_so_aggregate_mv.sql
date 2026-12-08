/*
This migration file is for issue #6800. 
1. Enhance aggregation logic for Senate and presidential data
2. Rename indexes that was left out in V0327
Previous version: V0328
*/
DROP MATERIALIZED VIEW IF EXISTS public.ofec_ie_so_aggregate_mv_tmp;

CREATE MATERIALIZED VIEW IF NOT EXISTS public.ofec_ie_so_aggregate_mv_tmp AS
WITH records AS (
        SELECT se.cmte_id,
            se.s_o_cand_id AS cand_id,
            COALESCE(c.office, se.s_o_cand_office) AS office,
            COALESCE(c.state, se.s_o_cand_office_st) AS state,
            COALESCE(c.district, se.s_o_cand_office_district) AS district,
            se.election_cycle AS cycle,
                CASE
                    WHEN se.exp_tp::text = '24A' THEN 'O'::character varying
                    WHEN se.exp_tp::text = '24E' THEN 'S'::character varying
                    ELSE 'Other'::character varying(5)
                END AS support_oppose_indicator,
            se.exp_amt
           FROM disclosure.fec_fitem_sched_e se
            LEFT JOIN ofec_candidate_history_mv c ON se.s_o_cand_id = c.candidate_id AND se.election_cycle = c.two_year_period
          WHERE se.memo_cd::text IS DISTINCT FROM 'X'::text
        UNION ALL
        SELECT f57.filer_cmte_id AS cmte_id,
            f57.s_o_cand_id AS cand_id,
            COALESCE(c.office, f57.s_o_cand_office) AS office,
            COALESCE(c.state, f57.s_o_cand_office_st) AS state,
            COALESCE(c.district, f57.s_o_cand_office_district) AS district,
            f57.election_cycle AS cycle,
                CASE
                    WHEN f57.exp_tp::text = '24A' THEN 'O'::character varying
                    WHEN f57.exp_tp::text = '24E' THEN 'S'::character varying
                    ELSE 'Other'::character varying(5)
                END AS support_oppose_indicator,
            f57.exp_amt
           FROM disclosure.fec_fitem_f57 f57
            LEFT JOIN ofec_candidate_history_mv c ON f57.s_o_cand_id = c.candidate_id AND f57.election_cycle = c.two_year_period
        )
 SELECT row_number() OVER () AS idx,
    records.cycle::integer AS cycle,
    records.office,
        CASE
            WHEN records.office= 'P' THEN 'US'
            ELSE records.state
        END AS state,
        CASE
            WHEN records.office IN ('P', 'S') THEN '00'::character varying
            ELSE records.district
        END AS district,
    records.support_oppose_indicator,
    sum(records.exp_amt) AS total
   FROM records
   GROUP BY records.cycle, records.office, 
        CASE
            WHEN records.office= 'P' THEN 'US'
            ELSE records.state
        END, 
        CASE
            WHEN records.office IN ('P', 'S') THEN '00'::character varying
            ELSE records.district
        END, 
        records.support_oppose_indicator
WITH DATA;

ALTER TABLE IF EXISTS public.ofec_ie_so_aggregate_mv_tmp OWNER TO fec;

GRANT ALL ON TABLE public.ofec_ie_so_aggregate_mv_tmp TO fec;

GRANT SELECT ON TABLE public.ofec_ie_so_aggregate_mv_tmp TO fec_read;

CREATE INDEX idx_ofec_ie_so_aggregate_mv_tmp_cycle_st_district
ON public.ofec_ie_so_aggregate_mv_tmp USING btree (cycle, state , district )
;

CREATE UNIQUE INDEX idx_ofec_ie_so_aggregate_mv_tmp_idx
ON public.ofec_ie_so_aggregate_mv_tmp USING btree (idx)
;

----switch---
DROP MATERIALIZED VIEW IF EXISTS public.ofec_ie_so_aggregate_mv;
ALTER MATERIALIZED VIEW IF EXISTS public.ofec_ie_so_aggregate_mv_tmp RENAME TO ofec_ie_so_aggregate_mv;

ALTER INDEX public.idx_ofec_ie_so_aggregate_mv_tmp_cycle_st_district RENAME TO idx_ofec_ie_so_aggregate_mv_cycle_st_district;

ALTER INDEX public.idx_ofec_ie_so_aggregate_mv_tmp_idx RENAME TO idx_ofec_ie_so_aggregate_mv_idx;

--------------------
-- Renaming indexes of ofec_sched_e_aggregate_candidate_mv
--------------------
ALTER INDEX public.idx_ofec_sched_e_agg_cand_mv_tmp_s_o_indicator RENAME TO idx_ofec_sched_e_agg_cand_mv_s_o_indicator;
  
ALTER INDEX public.idx_ofec_sched_e_agg_cand_mv_tmp_cand_id RENAME to idx_ofec_sched_e_agg_cand_mv_cand_id;

ALTER INDEX public.idx_ofec_sched_e_agg_cand_mv_tmp_cmte_id RENAME to idx_ofec_sched_e_agg_cand_mv_cmte_id;

ALTER INDEX public.idx_ofec_sched_e_agg_cand_mv_tmp_count RENAME to idx_ofec_sched_e_agg_cand_mv_count;

ALTER INDEX public.idx_ofec_sched_e_agg_cand_mv_tmp_cycle_cand_id RENAME to idx_ofec_sched_e_agg_cand_mv_cycle_cand_id;
  
ALTER INDEX public.idx_ofec_sched_e_agg_cand_mv_tmp_cycle_cmte_id RENAME to idx_ofec_sched_e_agg_cand_mv_cycle_cmte_id;
  
ALTER INDEX public.idx_ofec_sched_e_agg_cand_mv_tmp_cycle RENAME to idx_ofec_sched_e_agg_cand_mv_cycle;
  
ALTER INDEX public.idx_ofec_sched_e_agg_cand_mv_tmp_idx RENAME to idx_ofec_sched_e_agg_cand_mv_idx;

ALTER INDEX public.idx_ofec_sched_e_agg_cand_mv_tmp_total RENAME to idx_ofec_sched_e_agg_cand_mv_total;
