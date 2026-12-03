# Submission plan (due Sunday 6 December 2026)

## Mon 30 Nov: live LLM
- [ ] Put a Gemini API key in `.env`, set `LLM_PROVIDER=gemini`
- [ ] `python -m bankops.cli data/scenarios/sql_deadlock` and read the report critically
- [ ] If the model name is rejected, set `LLM_MODEL=gemini/<a current model>`

## Tue 1 Dec: review and push
- [ ] Walk through the code module by module and commit to GitHub as you go
- [ ] Confirm CI is green

## Wed 2 Dec: real integrations
- [ ] Sentry free project: seed it, set `SENTRY_MODE=real`, run one investigation
- [ ] Jira free site: set `JIRA_MODE=real`, approve one ticket

## Thu 3 Dec: evaluation
- [ ] Add harder incidents with overlapping symptoms, reported separately from the original 12
- [ ] Run both processes; check rows by hand; paste the table into the README

## Fri 4 Dec: deployment
- [ ] `docker compose -f docker/docker-compose.yml up --build`, Docker Hub push, Render with `UI_PASSWORD`

## Sat 5 Dec: video
- [ ] Record the demo and add all links to the README

## Sun 6 Dec: buffer and submit
- [ ] Fresh clone, follow the README, submit. Fix only what is broken.

## Demo video script (about 5 minutes)
1. Problem (40 s): correlating logs, alerts and runbooks by hand.
2. Architecture (60 s): five agents, tools per agent, approval gate.
3. Live demo (150 s): load `sql_deadlock`, watch agent progress, open the evidence references and
   show the matching log line, approve, show the Jira ticket.
4. Safety (30 s): upload a log containing a CNIC and card number; show them masked.
5. Metrics (30 s): evaluation table with its limits.
6. Retrospective (30 s): what worked, what you would change (semantic embeddings, job queue,
   harder scenarios).
