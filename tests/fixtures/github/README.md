# GitHub API test fixtures: SYNTHETIC

These files imitate the *shape* of GitHub REST API responses for `fastapi/fastapi`
so the connector can be tested offline and deterministically.

**They are not real issues and are never part of the public corpus.**
Every issue title starts with `[SYNTHETIC FIXTURE]` (asserted by a test). Author logins are
fake and deliberately present, to prove the connector does not store them. Fixture records
are only ever indexed into throw-away `cf-test-*` indexes and `*_test` databases.

* `repo_fastapi.json`: `GET /repos/fastapi/fastapi`
* `issues_page1.json` / `issues_page2.json`: `GET /repos/fastapi/fastapi/issues` (page 1 has a pull
  request, a null body, an issue without `updated_at`, and one whose `html_url` points elsewhere)
