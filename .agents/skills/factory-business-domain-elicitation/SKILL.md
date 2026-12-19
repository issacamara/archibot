---
name: factory-business-domain-elicitation
description: Supply domain-specific interview questions, hidden business rules and compliance probes for business requirements elicitation.
---

# Business Domain Elicitation

Identify the domain from the approved intake. When several apply, combine their banks and remove duplicates. Use the generic bank when none fits. Return candidate questions grouped by BRD section, each with why it matters and a recommended default answer. The calling phase owner chooses which questions to ask and in what order. Do not give legal or regulatory advice. Flag where a qualified reviewer must confirm a compliance requirement.

## Generic bank

- Who uses it, who pays for it, and who approves or audits it?
- What happens today without the system, and what does failure cost?
- Which actions must be reversible, and who may reverse them?
- What volumes, peaks and growth are expected in the first year?
- Which data is personal or sensitive, how long is it kept, and who may see it?
- How will success be measured, from which source, and over what period?

## Developer tools and CLIs

- Who runs it (developers, operators, CI), on which operating systems and shells, and how is it installed and upgraded?
- What is the reference behavior (an existing tool such as GNU coreutils, a spec or a prior version), and where may it deliberately differ? Which source wins when the KPI and the rule conflict?
- What are the exact input and output formats, encodings, line endings and locale rules? What happens with empty, blank, very large, binary or unterminated input?
- Which exit codes, error messages and stderr/stdout split must scripts rely on? What is the compatibility promise for them?
- Which flags, configuration files and environment variables exist, and what are their precedence and defaults?
- Is the output machine-parsed? Which format is stable, and how are changes versioned?
- How is it distributed and signed, and which supply-chain or license constraints apply?

## Finance and payments

- Which currencies, rounding rules and precision apply? Where is rounding applied?
- What are the settlement, refund, chargeback and reconciliation flows?
- Which actions need dual approval, limits or segregation of duties?
- What audit trail is required, and for how long must records be kept?
- Which regimes may apply, such as PCI DSS, PSD2/SCA, AML and KYC, or SOX? Who confirms them?
- How are fees, taxes and interest calculated, and who owns those rules?

## Healthcare

- Which data counts as protected health information, and who is the data controller?
- Which roles may read, write or override clinical data? How does break-glass access work?
- Does any output support a clinical decision? Who is accountable for it?
- Which regimes may apply, such as HIPAA, GDPR health data or medical device rules? Who confirms them?
- Which consent model applies, and how is consent withdrawn?

## E-commerce and retail

- What are the pricing, discount, tax and shipping rules by region?
- How do stock reservation, oversell and backorder work?
- What are the return, cancellation and partial fulfilment flows?
- Which promotions can be combined, and which cannot?

## HR and people

- Which employee data is sensitive, and which roles may see salary or performance data?
- Which jurisdictions apply for employment, retention and works council rules?
- What happens to data and access when someone leaves?

## B2B SaaS

- Is the product single tenant or multi-tenant? What must stay isolated between tenants?
- Which plans, limits and entitlements exist, and what happens when a limit is reached?
- Which admin, SSO, audit log and export features do customers expect?
- What availability and support commitments are made to customers?

## Public sector

- Which accessibility, transparency and records rules apply?
- Who are the non-digital users, and which assisted channel serves them?
- Which procurement, hosting or data residency constraints apply?
