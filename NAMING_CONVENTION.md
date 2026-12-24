# Repository Naming Convention

This document defines the naming and identification scheme for repositories in the
`Executive-Function-OS` GitHub organization.

## Principles

1. **Stable repository names.** Repository names are not renamed casually: custom
   domains, deployment integrations (Vercel, v0.app), and external clone URLs depend
   on them.
2. **Purpose identified via metadata.** Each repository's purpose is identified through
   its GitHub description and topics, not through its name.
3. **Purpose-based names for new repositories.** New repositories should use short,
   lowercase, hyphenated names that reflect their purpose (e.g. `percolation-import`).

## Repository Inventory

| Repository | Purpose |
|---|---|
| `executivefunctionos.com` | Organization website: static site, interactive demos, serverless API, and public-interest archives (e.g. DLCD Division 47 rulemaking). |
| `JustiTeX` | Golden open-access court pleading generator: Markdown to court-compliant 28-line PDF via LaTeX. |
| `percolation-import` | BMS 4.0 Percolation Engine: Next.js research app for Google Drive activity analysis, DBSCAN behavioral modes, and percolation simulation. |
| `Filing-pipeline` | Filing pipeline (purpose to be documented). |

## GitHub Metadata

Each repository should have a description and topics set on its GitHub page
(Settings &rarr; General, or via `gh repo edit`):

### executivefunctionos.com
- Description: Executive Function OS organization website — static site, interactive demos, and documentation
- Topics: executive-function, website, static-site, documentation, demos

### JustiTeX
- Description: Golden open-access court pleading generator — Markdown to court-compliant 28-line PDF via LaTeX
- Topics: legal, latex, pleadings, access-to-justice, pdf, pro-se

### percolation-import
- Description: Executive Function OS BMS 4.0 Percolation Engine — Next.js research app for behavioral analysis and percolation simulation
- Topics: nextjs, research, dbscan, percolation, behavioral-analysis
