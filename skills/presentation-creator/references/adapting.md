# Adapting an Existing Talk

1. Check if the talk has been ingested by the vault. If not, process it first.
2. Read the original talk's analysis from `{vault_root}/analyses/`.
3. Copy the previous deck as the starting point — do NOT start from a fresh
   template.
4. Prepare the [improvement goal checklist](#improvement-goal-checklist).
   Also check footer, shownotes slug, time-sensitive
   content, slide budget, profanity register, locale references, commercial
   intent. For a poster-theatrical deck, compose a fresh footer from the
   current speaker profile's `design_rules.footer.elements`, resolving venue
   values for the new event. Never copy the source talk's
   `style_anchor.embedded_footer`. Use the fresh text in the illustration
   strategy's footer check before rendering.
5. Start at Phase 1 with the original outline metadata pre-filled and modify it
   as needed.
6. Review applicable goals in [Phase 4](phase4-guardrails.md#15-improvement-goal-coverage).
7. For structural deck work after the outline is approved, invoke
   `Skill(skill: "presentation-builder")` with the copied deck and requested edits.
   Keep the existing deck rather than rebuilding from a fresh template.

## Improvement Goal Checklist

Use this checklist for both adaptations and substantive revisions of existing
talks, including revisions that resume at Phase 4. For a revision, use the
existing talk folder as the source and follow the skill's resume path.

1. After resolving the authoring runtime, read the tracking database through
   the same owner command used by vault-clarification:

   ```bash
   "{python_path}" "{speaker_toolkit_root}/skills/vault-ingress/scripts/read-tracking-database.py" \
     "{database}"
   ```

   `{database}` is the `database` path that runtime resolution emitted, so the
   goals come from the same database the rest of the task uses.

   On exit 0, read `database.improvement_goals` from the JSON report. An absent
   array in a usable legacy snapshot means there are no recorded goals. On
   exit 2, surface the reader's diagnostic and resolve the read failure before
   completing the checklist.

2. Read `next-delivery.md` in the source talk folder if it exists. Use its
   notes, slide references, and evidence to inform checklist items and
   applicability. Leave the source file and tracking database untouched.

3. List every ongoing goal by ID with its metric and target. Include goals
   with status `active`, `improving`, `stalled`, or `regressed`. Have the
   author review each goal with the speaker and mark it **applies** or
   **does not apply** to this talk. Use the goal's wording and source material
   to identify goals for the next delivery of this talk family, and include
   general delivery goals in the same review. Make every applicable goal a
   required checklist item and carry the checklist into Phase 4.
