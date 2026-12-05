# Reviewer portal guide

## Scope of this portal version

The internal portal lets a signed-in reviewer inspect generated internal
drafts, start review, request changes with a reason, and approve a complete
source-backed proposal. Approval is internal only: it does not export, share,
or send anything to a customer.

## Review a persisted draft

1. Sign in through the local portal address configured by the administrator.
2. On **Draft proposal**, select a record under **Persisted drafts**.
3. Check the **Original event brief** against the extracted brief.
4. Confirm the regional specification, locale, currency, timezone, catalog,
   and rules version are appropriate for the event.
5. Review every line item, total, warning, and **Approved-source reference**.
   Each displayed source reference identifies its approved source and precise
   recorded location.
6. Select **Start review** after the draft is ready for review.
7. If a correction is needed, select **Request changes** and record a clear
   reason. Create a fresh source-backed draft after the correction; do not
   treat the old rendered document as amended.
8. An allowlisted reviewer may select **Approve internal proposal** only after
   the review is complete. Confirm the audit history records the transition.
9. Download the DOCX or PDF draft only if you need an offline review copy.

## Safety warning

Do not send a proposal to a customer. The portal does not export or deliver
approved files in this version. It also does not apply manual price, quantity,
or inclusion overrides: changing a rendered figure without approved regional
re-pricing and re-rendering rules would make the document unreliable.
