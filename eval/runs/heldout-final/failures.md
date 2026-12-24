# Failure analysis: heldout-final

Queries with nDCG@10 < 0.6 for at least one arm. `rank` = position of the first relevant document (grade >= 1), `-` if none in the top 10.

## q014 [error_message] RuntimeError: Task attached to a different loop
- nDCG@10: bm25 1.00, hybrid 0.63, vector 0.39
- first relevant rank: bm25 1, hybrid 2, vector 5
- relevant: F:advanced/async-tests.md=2
- bm25 top3: F:advanced/async-tests.md*, F:tutorial/background-tasks.md, F:tutorial/bigger-applications.md
- hybrid top3: F:tutorial/background-tasks.md, F:advanced/async-tests.md*, F:advanced/advanced-dependencies.md
- vector top3: F:tutorial/background-tasks.md, O:_vector-search/ai-search/hybrid-search/search-after.md, O:_vector-search/ai-search/hybrid-search/fusion-mode.md

## q019 [error_message] Field required missing query parameter error
- nDCG@10: bm25 0.76, hybrid 0.67, vector 0.39
- first relevant rank: bm25 1, hybrid 2, vector 6
- relevant: F:tutorial/query-params-str-validations.md=1, F:tutorial/query-params.md=2
- bm25 top3: F:tutorial/query-params-str-validations.md*, O:_query-dsl/full-text/combined-fields.md, F:tutorial/query-params.md*
- hybrid top3: O:_query-dsl/full-text/combined-fields.md, F:tutorial/query-params.md*, F:tutorial/query-params-str-validations.md*
- vector top3: O:_query-dsl/full-text/combined-fields.md, O:_query-dsl/full-text/match-phrase-prefix.md, O:_query-dsl/full-text/query-string.md

## q024 [paraphrase] keep configuration and secrets out of the source code
- nDCG@10: bm25 0.76, hybrid 0.92, vector 0.38
- first relevant rank: bm25 1, hybrid 1, vector 3
- relevant: F:advanced/settings.md=2, F:environment-variables.md=1
- bm25 top3: F:environment-variables.md*, F:advanced/generate-clients.md, F:advanced/settings.md*
- hybrid top3: F:advanced/settings.md*, F:tutorial/security/get-current-user.md, O:_vector-search/ai-search/hybrid-search/fusion-mode.md
- vector top3: F:how-to/conditional-openapi.md, F:tutorial/security/get-current-user.md, F:advanced/settings.md*

## q027 [paraphrase] hide private fields such as passwords from what gets returned to callers
- nDCG@10: bm25 0.54, hybrid 0.41, vector 0.33
- first relevant rank: bm25 2, hybrid 3, vector 6
- relevant: F:tutorial/extra-models.md=1, F:tutorial/response-model.md=2, F:tutorial/sql-databases.md=1
- bm25 top3: F:tutorial/security/simple-oauth2.md, F:tutorial/response-model.md*, F:how-to/conditional-openapi.md
- hybrid top3: F:tutorial/security/simple-oauth2.md, F:how-to/conditional-openapi.md, F:tutorial/extra-models.md*
- vector top3: O:_vector-search/performance-tuning-search.md, F:tutorial/security/simple-oauth2.md, F:tutorial/request-form-models.md

## q032 [paraphrase] find items whose vectors are within a given distance of a point
- nDCG@10: bm25 1.00, hybrid 0.39, vector 0.32
- first relevant rank: bm25 1, hybrid 5, vector 8
- relevant: O:_vector-search/specialized-operations/radial-search-knn.md=2
- bm25 top3: O:_vector-search/specialized-operations/radial-search-knn.md*, O:_vector-search/vector-search-techniques/painless-functions.md, O:_vector-search/getting-started/concepts.md
- hybrid top3: O:_vector-search/getting-started/concepts.md, O:_vector-search/vector-search-techniques/index.md, O:_vector-search/getting-started/index.md
- vector top3: O:_vector-search/getting-started/index.md, O:_vector-search/vector-search-techniques/index.md, O:_vector-search/getting-started/vector-search-basics.md

## q033 [paraphrase] use less disk space for stored embeddings while indexing
- nDCG@10: bm25 0.37, hybrid 0.19, vector 0.38
- first relevant rank: bm25 5, hybrid 3, vector 1
- relevant: O:_vector-search/getting-started/concepts.md=1, O:_vector-search/performance-tuning-indexing.md=2
- bm25 top3: O:_vector-search/creating-vector-index.md, O:_vector-search/vector-search-techniques/index.md, O:_vector-search/getting-started/vector-search-basics.md
- hybrid top3: O:_vector-search/creating-vector-index.md, O:_vector-search/vector-search-techniques/index.md, O:_vector-search/getting-started/concepts.md*
- vector top3: O:_vector-search/getting-started/concepts.md*, O:_vector-search/creating-vector-index.md, O:_vector-search/vector-search-techniques/index.md

## q034 [paraphrase] narrow vector search to documents matching a condition without slowing it down
- nDCG@10: bm25 0.22, hybrid 0.00, vector 0.28
- first relevant rank: bm25 1, hybrid -, vector 2
- relevant: O:_vector-search/ai-search/hybrid-search/pre-filtering.md=1, O:_vector-search/filter-search-knn/efficient-knn-filtering.md=2, O:_vector-search/filter-search-knn/index.md=2, O:_vector-search/filter-search-knn/post-filtering.md=1, O:_vector-search/filter-search-knn/scoring-script-filter.md=1
- bm25 top3: O:_vector-search/ai-search/hybrid-search/pre-filtering.md*, O:_vector-search/specialized-operations/vector-search-mmr.md, F:how-to/conditional-openapi.md
- hybrid top3: O:_vector-search/getting-started/concepts.md, O:_vector-search/specialized-operations/vector-search-mmr.md, O:_vector-search/index.md
- vector top3: O:_vector-search/getting-started/concepts.md, O:_vector-search/filter-search-knn/index.md*, O:_vector-search/vector-search-techniques/index.md

## q036 [paraphrase] check my endpoints automatically without starting a real server
- nDCG@10: bm25 0.00, hybrid 0.00, vector 0.00
- first relevant rank: bm25 -, hybrid -, vector -
- relevant: F:advanced/async-tests.md=1, F:advanced/testing-dependencies.md=1, F:tutorial/testing.md=2
- bm25 top3: F:advanced/strict-content-type.md, F:advanced/sub-applications.md, F:advanced/behind-a-proxy.md
- hybrid top3: F:advanced/behind-a-proxy.md, F:deployment/concepts.md, F:deployment/manually.md
- vector top3: F:tutorial/frontend.md, F:deployment/concepts.md, F:advanced/behind-a-proxy.md

## q038 [paraphrase] customise the JSON that is returned when something goes wrong
- nDCG@10: bm25 0.30, hybrid 0.63, vector 0.50
- first relevant rank: bm25 9, hybrid 2, vector 3
- relevant: F:tutorial/handling-errors.md=2
- bm25 top3: F:tutorial/response-status-code.md, F:tutorial/stream-json-lines.md, F:tutorial/encoder.md
- hybrid top3: F:advanced/response-directly.md, F:tutorial/handling-errors.md*, F:advanced/custom-response.md
- vector top3: F:advanced/response-directly.md, F:advanced/custom-response.md, F:tutorial/handling-errors.md*

## q046 [how_to] How do I cap how large an uploaded request can be?
- nDCG@10: bm25 0.32, hybrid 1.00, vector 1.00
- first relevant rank: bm25 8, hybrid 1, vector 1
- relevant: F:advanced/request-body-limits.md=2
- bm25 top3: F:how-to/index.md, F:how-to/general.md, F:tutorial/security/first-steps.md
- hybrid top3: F:advanced/request-body-limits.md*, F:tutorial/request-files.md, F:advanced/advanced-dependencies.md
- vector top3: F:advanced/request-body-limits.md*, F:advanced/advanced-dependencies.md, F:tutorial/request-forms-and-files.md

## q060 [cross_source] increase indexing threads for vector ingestion
- nDCG@10: bm25 0.87, hybrid 0.60, vector 0.50
- first relevant rank: bm25 1, hybrid 2, vector 3
- relevant: O:_vector-search/performance-tuning-indexing.md=2, O:_vector-search/settings.md=1
- bm25 top3: O:_vector-search/performance-tuning-indexing.md*, O:_vector-search/creating-vector-index.md, O:_vector-search/ai-search/hybrid-search/index.md
- hybrid top3: O:_vector-search/ai-search/hybrid-search/index.md, O:_vector-search/performance-tuning-indexing.md*, O:_vector-search/creating-vector-index.md
- vector top3: O:_vector-search/creating-vector-index.md, O:_vector-search/index.md, O:_vector-search/performance-tuning-indexing.md*

