# Failure analysis: dev-final

Queries with nDCG@10 < 0.6 for at least one arm. `rank` = position of the first relevant document (grade >= 1), `-` if none in the top 10.

## q005 [exact_identifier] knn_vector
- nDCG@10: bm25 0.73, hybrid 0.95, vector 0.59
- first relevant rank: bm25 1, hybrid 1, vector 1
- relevant: O:_vector-search/creating-vector-index.md=2, O:_vector-search/vector-search-techniques/approximate-knn.md=1, O:_vector-search/vector-search-techniques/knn-score-script.md=1
- bm25 top3: O:_vector-search/vector-search-techniques/approximate-knn.md*, O:_vector-search/filter-search-knn/efficient-knn-filtering.md, O:_vector-search/vector-search-techniques/knn-score-script.md*
- hybrid top3: O:_vector-search/creating-vector-index.md*, O:_vector-search/vector-search-techniques/knn-score-script.md*, O:_vector-search/index.md
- vector top3: O:_vector-search/vector-search-techniques/knn-score-script.md*, O:_vector-search/index.md, O:_vector-search/getting-started/concepts.md

## q006 [exact_identifier] ef_search
- nDCG@10: bm25 1.00, hybrid 1.00, vector 0.00
- first relevant rank: bm25 1, hybrid 1, vector -
- relevant: O:_vector-search/settings.md=2
- bm25 top3: O:_vector-search/settings.md*, O:_vector-search/specialized-operations/radial-search-knn.md
- hybrid top3: O:_vector-search/settings.md*, O:_vector-search/filter-search-knn/filtering-in-sparse-search.md, O:_vector-search/specialized-operations/radial-search-knn.md
- vector top3: O:_vector-search/filter-search-knn/filtering-in-sparse-search.md, O:_query-dsl/full-text/query-string.md, O:_query-dsl/full-text/simple-query-string.md

## q013 [exact_identifier] max_result_window
- nDCG@10: bm25 0.00, hybrid 0.92, vector 0.92
- first relevant rank: bm25 -, hybrid 1, vector 1
- relevant: O:_vector-search/ai-search/hybrid-search/fusion-mode.md=2, O:_vector-search/ai-search/hybrid-search/pagination.md=2
- bm25 top3: 
- hybrid top3: O:_vector-search/ai-search/hybrid-search/fusion-mode.md*, O:_query-dsl/full-text/query-string.md, O:_vector-search/ai-search/hybrid-search/pagination.md*
- vector top3: O:_vector-search/ai-search/hybrid-search/fusion-mode.md*, O:_query-dsl/full-text/query-string.md, O:_vector-search/ai-search/hybrid-search/pagination.md*

## q021 [paraphrase] run some code after the response has already been sent to the client
- nDCG@10: bm25 0.71, hybrid 0.56, vector 0.53
- first relevant rank: bm25 1, hybrid 2, vector 2
- relevant: F:advanced/advanced-dependencies.md=1, F:tutorial/background-tasks.md=2, F:tutorial/dependencies/dependencies-with-yield.md=1
- bm25 top3: F:advanced/advanced-dependencies.md*, F:tutorial/dependencies/dependencies-with-yield.md*, F:tutorial/middleware.md
- hybrid top3: F:tutorial/middleware.md, F:advanced/advanced-dependencies.md*, F:tutorial/response-status-code.md
- vector top3: F:tutorial/middleware.md, F:tutorial/background-tasks.md*, F:tutorial/handling-errors.md

## q022 [paraphrase] let the user download a file from an endpoint
- nDCG@10: bm25 0.00, hybrid 0.15, vector 0.13
- first relevant rank: bm25 -, hybrid 5, vector 7
- relevant: F:advanced/custom-response.md=2, F:tutorial/static-files.md=1
- bm25 top3: F:deployment/https.md, F:how-to/custom-docs-ui-assets.md, F:tutorial/bigger-applications.md
- hybrid top3: F:deployment/https.md, F:how-to/custom-docs-ui-assets.md, F:tutorial/request-files.md
- vector top3: F:tutorial/request-files.md, F:deployment/https.md, F:advanced/stream-data.md

## q023 [paraphrase] restrict which websites in a browser are allowed to call my API
- nDCG@10: bm25 0.52, hybrid 1.00, vector 0.67
- first relevant rank: bm25 3, hybrid 1, vector 2
- relevant: F:advanced/strict-content-type.md=1, F:tutorial/cors.md=2
- bm25 top3: F:advanced/async-tests.md, F:advanced/generate-clients.md, F:advanced/strict-content-type.md*
- hybrid top3: F:tutorial/cors.md*, F:advanced/strict-content-type.md*, F:tutorial/cookie-param-models.md
- vector top3: F:how-to/conditional-openapi.md, F:tutorial/cors.md*, F:advanced/strict-content-type.md*

## q025 [paraphrase] what runs when the application boots up and when it shuts down
- nDCG@10: bm25 1.00, hybrid 1.00, vector 0.33
- first relevant rank: bm25 1, hybrid 1, vector 7
- relevant: F:advanced/lifespan.md=2
- bm25 top3: F:advanced/lifespan.md*, F:deployment/docker.md, O:_vector-search/index.md
- hybrid top3: F:advanced/lifespan.md*, F:deployment/concepts.md, F:deployment/manually.md
- vector top3: F:deployment/concepts.md, F:tutorial/first-steps.md, F:deployment/manually.md

## q026 [paraphrase] only let logged in people see this endpoint
- nDCG@10: bm25 0.16, hybrid 0.58, vector 0.58
- first relevant rank: bm25 2, hybrid 2, vector 2
- relevant: F:advanced/security/http-basic-auth.md=1, F:tutorial/security/first-steps.md=2, F:tutorial/security/get-current-user.md=1, F:tutorial/security/oauth2-jwt.md=1, F:tutorial/security/simple-oauth2.md=1
- bm25 top3: F:deployment/https.md, F:tutorial/security/simple-oauth2.md*, F:tutorial/response-model.md
- hybrid top3: F:advanced/strict-content-type.md, F:tutorial/security/simple-oauth2.md*, F:tutorial/security/oauth2-jwt.md*
- vector top3: F:advanced/strict-content-type.md, F:tutorial/security/oauth2-jwt.md*, F:tutorial/security/simple-oauth2.md*

## q045 [how_to] How do I turn off the interactive API documentation in production?
- nDCG@10: bm25 0.32, hybrid 0.64, vector 1.00
- first relevant rank: bm25 3, hybrid 1, vector 1
- relevant: F:how-to/conditional-openapi.md=2, F:how-to/custom-docs-ui-assets.md=1, F:tutorial/metadata.md=1
- bm25 top3: F:deployment/docker.md, F:how-to/general.md, F:how-to/conditional-openapi.md*
- hybrid top3: F:how-to/conditional-openapi.md*, F:deployment/docker.md, F:how-to/general.md
- vector top3: F:how-to/conditional-openapi.md*, F:tutorial/metadata.md*, F:how-to/custom-docs-ui-assets.md*

## q055 [cross_source] filter documents before the approximate nearest neighbor search runs
- nDCG@10: bm25 0.42, hybrid 0.75, vector 0.72
- first relevant rank: bm25 3, hybrid 1, vector 1
- relevant: O:_vector-search/ai-search/hybrid-search/pre-filtering.md=1, O:_vector-search/filter-search-knn/efficient-knn-filtering.md=2, O:_vector-search/filter-search-knn/index.md=2, O:_vector-search/filter-search-knn/scoring-script-filter.md=1
- bm25 top3: O:_vector-search/vector-search-techniques/index.md, O:_vector-search/vector-search-techniques/knn-score-script.md, O:_vector-search/filter-search-knn/index.md*
- hybrid top3: O:_vector-search/filter-search-knn/index.md*, O:_vector-search/vector-search-techniques/index.md, O:_vector-search/vector-search-techniques/knn-score-script.md
- vector top3: O:_vector-search/filter-search-knn/index.md*, O:_vector-search/ai-search/hybrid-search/index.md, O:_vector-search/vector-search-techniques/approximate-knn.md

## q059 [cross_source] paginate with skip and limit when reading rows from a database
- nDCG@10: bm25 0.87, hybrid 0.43, vector 0.15
- first relevant rank: bm25 1, hybrid 4, vector 5
- relevant: F:tutorial/query-params.md=1, F:tutorial/sql-databases.md=2
- bm25 top3: F:tutorial/sql-databases.md*, O:_vector-search/ai-search/hybrid-search/fusion-mode.md, F:how-to/testing-database.md
- hybrid top3: O:_vector-search/ai-search/hybrid-search/collapse.md, O:_vector-search/ai-search/hybrid-search/pagination.md, O:_vector-search/ai-search/hybrid-search/fusion-mode.md
- vector top3: O:_vector-search/ai-search/hybrid-search/pagination.md, O:_vector-search/ai-search/hybrid-search/fusion-mode.md, O:_vector-search/ai-search/hybrid-search/collapse.md

