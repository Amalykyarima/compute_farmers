const $ = id => document.getElementById(id);
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const gbp = (micro, dp = 5) => micro == null ? "Unavailable" : "£" + (micro / 1e6).toFixed(dp);
const pounds = micro => "£" + Math.round(micro / 1e6).toLocaleString("en-GB");
const num = v => v == null ? "Unavailable" : Number(v).toLocaleString("en-GB");
const stat = (label, value) => `<div><span>${esc(label)}</span><b>${esc(value)}</b></div>`;
let state = null, modelChosen = false;

async function api(path, method = "GET", body) {
  const res = await fetch("/api" + path, {
    method, headers: body ? { "Content-Type": "application/json" } : {}, body: body && JSON.stringify(body),
  });
  const data = res.status === 204 ? null : await res.json().catch(() => ({}));
  return { ok: res.ok, status: res.status, data };
}

function errorText(r) {
  const d = r.data?.detail;
  return Array.isArray(d) ? d.map(e => `${e.loc.at(-1)}: ${e.msg}`).join("; ") : d || r.data?.message || `HTTP ${r.status}`;
}

// Disable the button while its action runs, and always surface failures.
async function busy(button, fn) {
  button.disabled = true;
  try { await fn(); } catch (e) { alert("Request failed: " + e.message); } finally { button.disabled = false; refresh(); }
}

function describe(r) {
  const p = r.payload;
  switch (r.event_type) {
    case "boot": return "Control plane started";
    case "node_registered": return `Registered ${p.name}`;
    case "node_removed": return `Removed ${p.name}`;
    case "health_check": return p.status === "healthy" ? `${p.name} healthy, ${(p.rtt_us / 1000).toFixed(1)} ms` : `${p.name} unreachable: ${p.error}`;
    case "model_discovered": return `${p.name} serves ${p.models.join(", ")}`;
    case "model_deployed": return `Deployed ${p.model} to ${p.name}`;
    case "routing_decision": return `Routing: ${p.explanation}`;
    case "budget_reserved": return `Reserved ${gbp(p.requested_micro)} on ${p.node}`;
    case "budget_denied": return `Denied: needs ${gbp(p.requested_micro)}, only ${gbp(p.remaining_micro)} left. Node not called.`;
    case "budget_settled": return `Settled ${gbp(p.measured_micro)} measured, returned ${gbp(p.returned_micro)}`;
    case "budget_released": return `Released ${gbp(p.released_micro)}: ${p.reason}`;
    case "budget_cap_changed": return `Cap changed from ${gbp(p.from_micro)} to ${gbp(p.to_micro)}`;
    case "inference_completed": return `${p.node} produced ${num(p.output_tokens)} tokens in ${num(p.wall_ms)} ms`;
    case "inference_failed": return `${p.node} failed: ${p.error}`;
    case "credit_line_changed": return `Credit line ${pounds(p.from_micro)} to ${pounds(p.to_micro)}${p.breached.length ? ". " + p.breached.join("; ") : ""}`;
    case "demo_reset": return "Demo reset. The chain continues.";
    default: return r.event_type;
  }
}

function setOptions(select, options) {
  const html = options.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join("");
  if (select.dataset.html === html) return;
  const keep = select.value;
  select.innerHTML = select.dataset.html = html;
  if (options.some(([v]) => v === keep)) select.value = keep;
}

function setHTML(el, html) {  // skip identical updates so polling never steals focus or scroll
  if (el.dataset.html !== html) el.innerHTML = el.dataset.html = html;
}

// Roll the headline figure to its new value, so a change in credit is impossible to miss.
let shown = null, rolling = 0;
function countTo(target) {
  if (target === shown) return;
  const from = shown, start = performance.now(), run = ++rolling;
  shown = target;
  if (from === null || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const step = t => {
    const el = document.querySelector("#credit-body .big");
    if (run !== rolling || !el) return;
    const p = Math.min(1, Math.max(0, (t - start) / 700));
    el.textContent = pounds(from + (target - from) * (1 - (1 - p) ** 3));
    if (p < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

function render(s) {
  state = s;
  const b = s.budget, pct = v => b.cap ? Math.min(100, v / b.cap * 100) : 0;
  setHTML($("budget-stats"), stat("Cap", gbp(b.cap)) + stat("Spent", gbp(b.spent)) + stat("Reserved", gbp(b.reserved)) + stat("Remaining", gbp(b.remaining)));
  $("bar-spent").style.width = pct(b.spent) + "%";
  $("bar-reserved").style.width = pct(b.reserved) + "%";
  $("budget").classList.toggle("warn", b.spent + b.reserved >= b.cap * 0.8);
  $("formula").textContent = `Admit only if ${gbp(b.spent)} spent + ${gbp(b.reserved)} reserved + worst case of next request ≤ ${gbp(b.cap)}`;
  if (!$("cap").value && document.activeElement !== $("cap")) $("cap").value = b.cap / 1e6;

  const k = s.credit, live = k.nodes.filter(n => n.live);
  $("credit").classList.toggle("frozen", !k.open);
  setHTML($("credit-body"), `<div><span class="muted">Available to borrow</span><b class="big ${k.open ? "ok-text" : "bad-text"}">${pounds(k.available_micro)}</b>
    <span class="${k.open ? "muted" : "bad-text"}">${k.open ? "All conditions met" : "Borrowing frozen"}</span></div>
    <div><ul>${k.covenants.map(c => `<li><b class="${c.ok ? "ok-text" : "bad-text"}">${c.ok ? "Met" : "Broken"}</b><span>${esc(c.name)}</span><span class="muted">${esc(c.detail)}</span></li>`).join("")}</ul>
    <p class="note">Counts only nodes proven live by signed checks: ${live.length} × ${pounds(k.node_value_micro)} assumed value × ${k.advance_percent}% = ${pounds(k.borrowing_base_micro)} of collateral support.</p></div>`);

  countTo(k.available_micro);

  setHTML($("nodes"), s.nodes.map(n => {
    const healthy = n.status === "healthy";
    return `<tr>
      <td><b>${esc(n.name)}</b><small>${esc(n.endpoint)}</small><small>${esc(n.hardware)}</small></td>
      <td><i class="dot ${healthy ? "ok" : "bad"}"></i>${esc(n.status)}<small>${esc(n.last_error)}</small></td>
      <td class="num">${n.rtt_us == null ? "Unavailable" : (n.rtt_us / 1000).toFixed(1) + " ms"}<small>${n.rtt_us == null ? "" : '<span class="badge measured">Measured</span>'}</small></td>
      <td>${n.models.length ? n.models.map(esc).join("<br>") : "None found"}</td>
      <td class="num">${gbp(n.hourly_rate_micro, 2)}/h<small><span class="badge assumed">Assumption</span></small></td>
      <td class="num">${n.in_flight} / ${n.max_concurrency}</td>
      <td class="muted">Unavailable</td>
      <td class="actions"><button data-act="check" data-id="${esc(n.id)}">Check</button><button data-act="deploy" data-id="${esc(n.id)}" ${healthy ? "" : "disabled"}>Deploy model</button><button data-act="remove" data-id="${esc(n.id)}">Remove</button></td>
    </tr>`;
  }).join("") || '<tr><td colspan="8" class="muted">No nodes yet. Add one to start routing.</td></tr>');

  const m = s.market_rate;
  setHTML($("market"), m
    ? `Market context from Linkup, retrieved ${esc(new Date(m.retrieved_at).toLocaleString("en-GB"))}: ${esc(m.answer)} ${m.sources.map(x => `<a href="${esc(x.url)}" target="_blank" rel="noopener">${esc(x.name || x.url)}</a>`).join(", ")}. Not used in the cost figures.`
    : s.partners.linkup ? '<button data-act="market">Get a sourced GPU market price</button>' : "Node rates are demo assumptions set by the operator.");

  setOptions($("model"), [...new Set(s.nodes.flatMap(n => n.models))].sort().map(x => [x, x]));
  if (!modelChosen && [...$("model").options].some(o => o.value === s.default_model)) { $("model").value = s.default_model; modelChosen = true; }
  setOptions($("pin"), [["", "Auto-route"], ...s.nodes.map(n => [n.id, "Pin to " + n.name])]);

  const chart = (title, list) => {
    const max = Math.max(...list.map(x => x.cost_per_1k_micro), 1);
    return `<h3>${title}, £ per 1k output tokens</h3>` + list.map(x => `<div class="bar-row" title="${num(x.output_tokens)} tokens over ${x.requests} requests, ${gbp(x.cost_micro)} total"><span>${esc(x.name)}</span><i style="width:${x.cost_per_1k_micro / max * 100}%"></i><span class="num">${gbp(x.cost_per_1k_micro)}</span></div>`).join("");
  };
  const a = s.analytics, sum = k => a.by_node.reduce((t, x) => t + x[k], 0);
  setHTML($("analytics"), a.by_node.length
    ? `<div class="stats">${stat("Completed requests", num(sum("requests")))}${stat("Output tokens", num(sum("output_tokens")))}${stat("Compute time", (sum("wall_ms") / 1000).toFixed(1) + " s")}</div>${chart("By node", a.by_node)}${chart("By model", a.by_model)}<p class="note">Measured wall-clock time × the node's hourly rate. Time and tokens are measured; rates are assumptions.</p>`
    : '<p class="muted">Run a request to see what each token costs.</p>');

  $("fp").textContent = s.ledger.key_fingerprint.slice(0, 12) + "…";
  $("head").textContent = s.ledger.head.slice(0, 32) + "…";
  $("chain-count").textContent = `${num(s.ledger.records)} signed records`;
  setHTML($("timeline"), s.timeline.map(r => `<li class="${/denied|failed/.test(r.event_type) || r.payload.breached?.length ? "bad-text" : ""}"><span>#${r.seq}</span><time>${new Date(r.ts).toLocaleTimeString("en-GB")}</time><span>${esc(describe(r))}</span></li>`).join(""));
}

async function refresh() {
  try {
    const r = await api("/status");
    if (!r.ok) throw new Error(errorText(r));
    render(r.data);
    $("dot").className = "dot ok"; $("conn").textContent = "Connected";
  } catch (e) {
    console.error(e);
    $("dot").className = "dot bad"; $("conn").textContent = "Control plane unreachable";
  }
}

function routingHTML(d) {
  const c = d.candidates.map(x => `<tr><td>${esc(x.name)}</td><td class="num">${x.parts.latency.toFixed(4)}</td><td class="num">${x.parts.cost.toFixed(4)}</td><td class="num">${x.parts.load.toFixed(4)}</td><td class="num"><b>${x.score.toFixed(4)}</b></td></tr>`).join("");
  return `<p>${esc(d.explanation)}</p>` +
    (c ? `<div class="scroll"><table><thead><tr><th>Lowest score wins</th><th class="num">Latency</th><th class="num">Cost</th><th class="num">Load</th><th class="num">Score</th></tr></thead><tbody>${c}</tbody></table></div>` : "") +
    d.excluded.map(x => `<p class="bad-text">Excluded ${esc(x.name)}: ${esc(x.reason)}</p>`).join("");
}

function showResult(r) {
  const d = r.data, box = $("result");
  $("budget").classList.toggle("denied", r.status === 402);
  if (r.ok) {
    box.innerHTML = `<div class="box"><div class="answer">${esc(d.text)}</div><div class="stats">
      ${stat("Node", d.node)}${stat("Time", num(d.wall_ms) + " ms")}${stat("Tokens in / out", num(d.prompt_tokens) + " / " + num(d.output_tokens))}
      ${stat("Tokens/sec", num(d.tokens_per_sec))}${stat("Cost", gbp(d.cost_micro))}${stat("Per 1k tokens", gbp(d.cost_per_1k_micro))}</div>
      <p class="note">Reserved ${gbp(d.reserved_micro)} worst case, settled ${gbp(d.cost_micro)} measured.</p>${routingHTML(d.routing)}</div>`;
  } else if (r.status === 402) {
    const a = d.arithmetic, total = a.spent_micro + a.reserved_micro + a.requested_micro;
    box.innerHTML = `<div class="box bad"><b class="bad-text">Refused before any compute was used</b>
      <p class="formula">${gbp(a.spent_micro)} spent + ${gbp(a.reserved_micro)} reserved + ${gbp(a.requested_micro)} worst case = ${gbp(total)} &gt; ${gbp(a.cap_micro)} cap</p>
      <p>${esc(a.node)} was not called. ${gbp(a.remaining_micro)} of the budget remains.</p></div>`;
  } else {
    box.innerHTML = `<div class="box bad"><b class="bad-text">${esc(errorText(r))}</b>${d.routing ? routingHTML(d.routing) : ""}${d.error === "node_failed" ? `<p>Charged ${gbp(d.charged_micro)}. No response was made up.</p>` : ""}</div>`;
  }
}

$("run-form").onsubmit = e => {
  e.preventDefault();
  busy($("run"), async () => {
    $("budget").classList.remove("denied");
    $("result").innerHTML = '<p class="muted">Running…</p>';
    try {
      showResult(await api("/inference", "POST", {
        prompt: $("prompt").value, model: $("model").value, max_tokens: Number($("max-tokens").value), node_id: $("pin").value || null,
      }));
    } catch (err) { $("result").innerHTML = ""; throw err; }
  });
};
$("preview").onclick = e => busy(e.currentTarget, async () => {
  const r = await api("/routing/preview?model=" + encodeURIComponent($("model").value));
  $("result").innerHTML = r.ok ? `<div class="box">${routingHTML(r.data)}<p class="note">Preview only. Nothing was run or reserved.</p></div>` : `<div class="box bad">${esc(errorText(r))}</div>`;
});
$("cap-form").onsubmit = e => {
  e.preventDefault();
  busy(e.submitter || e.target.querySelector("button"), async () => {
    const r = await api("/budget", "PUT", { cap_micro: Math.round(Number($("cap").value) * 1e6) });
    if (!r.ok) alert(errorText(r));
  });
};
$("toggle-add").onclick = () => { $("add-form").hidden = !$("add-form").hidden; };
$("add-form").onsubmit = e => {
  e.preventDefault();
  const form = e.target, f = new FormData(form);
  busy(form.querySelector("button"), async () => {
    const r = await api("/nodes", "POST", {
      name: f.get("name"), endpoint: f.get("endpoint"), hardware: f.get("hardware"),
      hourly_rate_micro: Math.round(Number(f.get("rate")) * 1e6), max_concurrency: Number(f.get("max")),
    });
    if (!r.ok) return alert(errorText(r));
    form.reset(); form.hidden = true;
  });
};
document.addEventListener("click", e => {
  const button = e.target.closest("[data-act]");
  if (!button) return;
  const { act, id } = button.dataset, node = state.nodes.find(n => n.id === id);
  if (act === "check") busy(button, () => api(`/nodes/${id}/health-check`, "POST"));
  if (act === "remove" && confirm(`Remove ${node.name}?`)) busy(button, async () => {
    const r = await api(`/nodes/${id}`, "DELETE");
    if (!r.ok) alert(errorText(r));
  });
  if (act === "deploy") {
    const model = prompt(`Ollama model to deploy to ${node.name}`, "qwen2.5:0.5b");
    if (model) busy(button, async () => {
      const r = await api(`/nodes/${id}/deploy`, "POST", { model });
      alert(r.ok ? `${node.name} now serves ${r.data.models.join(", ")}` : errorText(r));
    });
  }
  if (act === "market") busy(button, async () => {
    const r = await api("/market-rate", "POST");
    if (!r.data.available) alert(r.data.error);
  });
});
$("verify").onclick = e => busy(e.currentTarget, async () => {
  const { data: d } = await api("/ledger/verify", "POST");
  $("verify-result").innerHTML = d.ok
    ? `<div class="box ok"><b class="ok-text">Chain verified: ${num(d.records_checked)} records</b><p>Trusted key <code>${esc(d.key_fingerprint)}</code></p></div>`
    : `<div class="box bad"><b class="bad-text">Verification failed at record ${esc(d.first_failure.seq)}</b><p>${esc(d.first_failure.reason)}</p></div>`;
});
$("tamper").onclick = e => busy(e.currentTarget, async () => {
  const { data: d } = await api("/ledger/tamper-demo", "POST");
  $("verify-result").innerHTML = `<div class="box bad"><p>Edited a copy, ${esc(d.change)}</p><b class="bad-text">${d.result.ok ? "Not detected" : `Caught at record ${esc(d.result.first_failure.seq)}: ${esc(d.result.first_failure.reason)}`}</b><p>Real chain untouched: ${d.real_chain.ok ? "still verifies" : "verification failed"}.</p></div>`;
});
for (const action of ["stop", "start"]) {
  $("plug-" + action).onclick = e => busy(e.currentTarget, async () => {
    const r = await api("/demo/outage/" + action, "POST");
    if (!r.ok) alert(errorText(r));
  });
}
$("copy-key").onclick = () => navigator.clipboard.writeText(state.ledger.key_fingerprint).then(() => { $("fp").textContent = "copied"; });
$("reset").onclick = e => {
  if (!confirm("Reset nodes, requests and budget? The audit chain is kept.")) return;
  busy(e.currentTarget, async () => {
    const r = await api("/reset", "POST");
    if (!r.ok) return alert(errorText(r));
    $("result").innerHTML = $("verify-result").innerHTML = $("cap").value = "";
    $("budget").classList.remove("denied");
  });
};
refresh();
setInterval(refresh, 2000);
