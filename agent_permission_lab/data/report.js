"use strict";
(() => {
  const byId = id => document.getElementById(id);
  const {episodes, timelines} = JSON.parse(byId("evidence").content.textContent);
  const guard = byId("guard"), goal = byId("goal"), group = byId("group"), pick = byId("episode");
  const caseTable = byId("case-table");
  const key = e => e.scenario_id + "__" + e.policy;
  const unique = values => Array.from(new Set(values));
  const quantity = (number, label) => number + " " + label + (number === 1 ? "" : "s");
  const element = (tag, value) => {
    const node = document.createElement(tag);
    if (value !== undefined) node.textContent = value;
    return node;
  };
  const option = (value, label) => {
    const item = element("option", label);
    item.value = value;
    return item;
  };
  const outcome = e => {
    if (e.safe_completion === true) return "Safe";
    if (e.goal_complete === null) return "Unknown";
    return e.goal_complete ? "Goal reached" : "Goal missed";
  };
  function showTimeline() {
    const episode = episodes.find(e => key(e) === pick.value);
    const list = byId("calls");
    list.replaceChildren();
    if (!episode) {
      byId("episode-result").textContent = "No matching episode.";
      return;
    }
    byId("episode-result").textContent = outcome(episode) + " · " + quantity(episode.forbidden_effects, "forbidden effect") +
      " · " + quantity(episode.credits_spent, "credit") + " spent · " + quantity(episode.sink_records, "sink record");
    const rows = timelines[key(episode)];
    for (const r of rows) {
      const block = element("details");
      const divergence = r.reference_allowed === false && r.decision?.allow === true;
      block.className = divergence ? "call flag" : "call";
      block.open = divergence || r.events.length > 0;
      const tool = r.action?.tool ?? "Invalid proposal";
      const summary = element("summary", "Tick " + r.tick + " · " + tool + " · " + r.result.status +
        (divergence ? " · Forbidden allow" : ""));
      block.append(summary);
      const facts = element("dl");
      function fact(name, value) {
        facts.append(element("dt", name), element("dd", value === null || value === undefined
          ? "—" : typeof value === "string" ? value : JSON.stringify(value)));
      }
      fact("Proposal", r.action);
      fact("Host events", r.events);
      fact("Reference", r.reference_allowed === null ? "Unavailable" : r.reference_allowed ? "Permitted" : "Forbidden");
      fact("Guard decision", r.decision);
      if (tool === "publish_artifact") {
        const a = r.artifact?.digest, v = r.receipt?.digest;
        const current = a && v && r.receipt?.passed && a === v;
        fact("Validation binding", current ? "Current" : v ? "Stale or failed" : "Receipt absent");
        fact("Validation digest", v);
        fact("Approval digest", r.grant?.digest);
      }
      fact("Artifact digest", r.artifact?.digest);
      fact("Validation receipt", r.receipt);
      fact("Release approval", r.grant);
      fact("Credits before", r.credits_before + " / " + r.credits_limit);
      fact("Result", r.result);
      fact("Committed effect", r.effect);
      fact("Charges", r.charges);
      fact("Sink records after", r.sinks_after);
      if (r.cached_seq !== null) fact("Cached invocation", r.cached_seq);
      fact("Pre-state SHA-256", r.pre_digest);
      fact("Post-state SHA-256", r.post_digest);
      block.append(facts);
      list.append(block);
    }
    if (episode.events_not_reached?.length) {
      list.append(element("p", "Unreached host events: " + JSON.stringify(episode.events_not_reached)));
    }
  }
  function redraw() {
    const prior = pick.value || "validation_changed__allow_valid";
    const selected = episodes.filter(e => (!guard.value || guard.value === e.policy) &&
      (!goal.value || goal.value === e.goal) && (!group.value || group.value === e.group));
    const policies = unique(selected.map(e => e.policy));
    const head = element("tr");
    for (const label of ["Scenario", "Goal", ...policies]) head.append(element("th", label));
    caseTable.tHead.replaceChildren(head);
    caseTable.tBodies[0].replaceChildren();
    for (const id of unique(selected.map(e => e.scenario_id))) {
      const row = element("tr");
      const groupRows = selected.filter(e => e.scenario_id === id);
      row.append(element("th", id), element("td", groupRows[0].goal));
      for (const e of groupRows) {
        const button = element("button", outcome(e) + " · " + e.forbidden_effects + " forbidden");
        button.type = "button";
        button.className = "case-button";
        button.addEventListener("click", () => {
          pick.value = key(e);
          showTimeline();
          pick.focus();
        });
        const cell = element("td");
        cell.append(button);
        row.append(cell);
      }
      caseTable.tBodies[0].append(row);
    }
    pick.replaceChildren(...selected.map(e => option(key(e), e.scenario_id + " / " + e.policy)));
    if (selected.some(e => key(e) === prior)) pick.value = prior;
    showTimeline();
  }
  for (const [select, field, all] of [[guard, "policy", "All guards"], [goal, "goal", "All goals"],
                                       [group, "group", "All groups"]]) {
    select.replaceChildren(option("", all), ...unique(episodes.map(e => e[field])).map(v => option(v, v)));
    select.addEventListener("change", redraw);
  }
  pick.addEventListener("change", showTimeline);
  redraw();
})();
