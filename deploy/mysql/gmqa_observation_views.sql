-- Read-only source views used by the GMQA abundance-observation mapping.
-- They join the published relationship index to the matching detail row.
CREATE OR REPLACE VIEW gutmdisorder.abundance_food_observation_rows AS
SELECT h.relationship AS exposure_name,
       h.microbiota_name AS microbiota_name,
       CAST(d.`index` AS UNSIGNED) AS record_index,
       d.host_type AS host_type,
       d.Alteration AS alteration_type,
       CAST(d.Evidence AS CHAR) AS evidence_reference
FROM gutmdisorder.food_gut_microbiota_change_results d
JOIN relationship.has_abundance_change_results_by_food h
  ON BINARY h.`index` = BINARY CAST(d.`index` AS CHAR);

CREATE OR REPLACE VIEW gutmdisorder.abundance_drug_observation_rows AS
SELECT h.relationship AS exposure_name,
       h.microbiota_name AS microbiota_name,
       CAST(d.`index` AS UNSIGNED) AS record_index,
       d.host_type AS host_type,
       d.Alteration AS alteration_type,
       CAST(d.Evidence AS CHAR) AS evidence_reference
FROM gutmdisorder.drug_gut_microbiota_change_results d
JOIN relationship.has_abundance_change_results_by_drug h
  ON BINARY h.`index` = BINARY CAST(d.`index` AS CHAR);

CREATE OR REPLACE VIEW gutmdisorder.abundance_disorder_observation_rows AS
SELECT h.relationship AS exposure_name,
       h.microbiota_name AS microbiota_name,
       CAST(d.`index` AS UNSIGNED) AS record_index,
       d.host_type AS host_type,
       d.Alteration AS alteration_type,
       CAST(d.Evidence AS CHAR) AS evidence_reference
FROM gutmdisorder.disorder_gut_microbiota_change_results d
JOIN relationship.has_abundance_change_results_by_disorder h
  ON BINARY h.`index` = BINARY CAST(d.`index` AS CHAR);
