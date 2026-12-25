# Phase 8 — Product presentation and demonstration

The Phase 8 site reuses the approved documentation snapshot and search worker without changing data, ranking or the local verification mechanism. The public application has a product-first search page, a ranking inspector, architecture and evidence views, and light/dark themes. The independent test gate rejects broken score-table header wrapping.

- Snapshot: `snapshot-v1-f0a207f6d27a`, 1,198 sections from 160 genuine documentation pages. All five data files and the ranking worker match the previous public release byte for byte.
- Candidate manifest SHA-256: `6dd83e82f5536711e89d147fe080c0e49394e809c2310cacbbea6e0396357d14` (11 files; 2,439,924 bytes).
- Local implementing run: 722 backend unit tests, 370 frontend tests, 99/99 real-Chrome checks on the exact candidate bundle, and zero production dependency vulnerabilities reported by the npm audit at test time. The 381 Phase 7 integration tests were not repeated in Phase 8 (no backend changes).
- The 89-second product demo shows real searches in the public site and full local system, with AI-generated narration. The owner reviewed and approved the final cut.
- Held-out ranking: hybrid versus BM25 difference +0.024 nDCG@10, paired interval −0.061 to +0.107. No superiority claim.
- The public demo is browser-side keyword search over a fixed snapshot, not a hosted backend or live ingestion service. All distributed and fault-tolerance evidence comes from controlled local tests on one machine.

[Public website](https://ankita2525.github.io/contextforge-demo/) · [Video release](https://github.com/Ankita2525/ContextForge/releases/tag/v1.0.0) · [Case study](CASE_STUDY.md)
