import json
import logging
import os
import queue
import re
import smtplib
import threading
import time
from email.message import EmailMessage
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps

import paho.mqtt.client as mqtt
import psycopg2
from psycopg2.extras import RealDictCursor
from flask import Flask, Response, jsonify, render_template_string, request, stream_with_context
from dotenv import load_dotenv

load_dotenv()



SCHEMA_SQL = "CREATE TABLE IF NOT EXISTS members (id BIGSERIAL PRIMARY KEY, member_no TEXT UNIQUE NOT NULL, full_name TEXT NOT NULL, email TEXT UNIQUE, active BOOLEAN NOT NULL DEFAULT TRUE, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());\nCREATE TABLE IF NOT EXISTS cards (id BIGSERIAL PRIMARY KEY, uid TEXT UNIQUE NOT NULL, member_id BIGINT NOT NULL REFERENCES members(id) ON DELETE CASCADE, active BOOLEAN NOT NULL DEFAULT TRUE, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), CONSTRAINT cards_uid_format CHECK (uid ~ '^[0-9A-F]{2}( [0-9A-F]{2})*$'));\nCREATE TABLE IF NOT EXISTS seats (id BIGSERIAL PRIMARY KEY, seat_code TEXT UNIQUE NOT NULL, zone TEXT NOT NULL DEFAULT 'General', status TEXT NOT NULL DEFAULT 'available' CHECK (status IN ('available','occupied','reserved')), member_id BIGINT REFERENCES members(id) ON DELETE SET NULL, assigned_uid TEXT, provisional BOOLEAN NOT NULL DEFAULT FALSE, assigned_at TIMESTAMPTZ, updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), CHECK ((status='available' AND member_id IS NULL AND assigned_uid IS NULL AND provisional=FALSE) OR (status IN ('occupied','reserved') AND member_id IS NOT NULL)));\nCREATE UNIQUE INDEX IF NOT EXISTS one_seat_per_member ON seats(member_id) WHERE member_id IS NOT NULL;\nCREATE TABLE IF NOT EXISTS access_logs (id BIGSERIAL PRIMARY KEY, event_type TEXT NOT NULL, uid TEXT, member_id BIGINT REFERENCES members(id) ON DELETE SET NULL, seat_id BIGINT REFERENCES seats(id) ON DELETE SET NULL, outcome TEXT NOT NULL DEFAULT 'info', details TEXT, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());\nCREATE INDEX IF NOT EXISTS access_logs_created_idx ON access_logs(created_at DESC);\nCREATE TABLE IF NOT EXISTS scan_guard (uid TEXT NOT NULL, direction TEXT NOT NULL, last_seen TIMESTAMPTZ NOT NULL, PRIMARY KEY(uid,direction));\nCREATE TABLE IF NOT EXISTS member_visits (id BIGSERIAL PRIMARY KEY, member_id BIGINT NOT NULL REFERENCES members(id) ON DELETE CASCADE, seat_id BIGINT REFERENCES seats(id) ON DELETE SET NULL, uid TEXT NOT NULL, entry_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), exit_at TIMESTAMPTZ, duration_seconds BIGINT);\nCREATE UNIQUE INDEX IF NOT EXISTS one_active_visit_per_member ON member_visits(member_id) WHERE exit_at IS NULL;"
PAGE = '<!doctype html>\n<html lang="en">\n<head>\n  <meta charset="utf-8">\n  <meta name="viewport" content="width=device-width,initial-scale=1">\n  <title>Smart Library | Access & Seat Dashboard</title>\n  <style>\n@import url(\'https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@400;500;600;700;800&display=swap\');\n:root{--navy:#102b3f;--ink:#183346;--muted:#718391;--line:#e4ebef;--paper:#f4f7f8;--teal:#168b80;--green:#23865d;--red:#c44949;--amber:#c58a27}\n*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font-family:\'DM Sans\',sans-serif}.topbar{height:76px;background:#fff;border-bottom:1px solid var(--line);display:flex;align-items:center;padding:0 clamp(20px,5vw,76px);gap:13px}.brand-mark{height:39px;width:39px;border-radius:12px;background:var(--navy);color:#fff;display:grid;place-items:center;font:800 15px Manrope}.brand{display:flex;flex-direction:column;gap:2px;letter-spacing:1.2px}.brand strong{font:800 13px Manrope}.brand span,.eyebrow{font-size:9px;letter-spacing:1.8px;color:var(--muted);font-weight:700}.live-indicators{margin-left:auto;display:flex;align-items:center;gap:20px;font-size:10px;color:var(--muted);letter-spacing:.8px}.indicator{display:flex;align-items:center;gap:7px}.indicator b{color:var(--ink);font-size:10px}.dot{width:8px;height:8px;border-radius:50%;background:#b7c2c9;display:inline-block}.dot.on{background:#20a36f;box-shadow:0 0 0 3px #e0f4eb}.dot.off{background:#d05b5b;box-shadow:0 0 0 3px #f9e6e6}.admin-button{border:1px solid var(--line);background:#fff;border-radius:8px;padding:9px 13px;color:var(--ink);font:600 11px \'DM Sans\';cursor:pointer}.shell{max-width:1440px;margin:auto;padding:34px clamp(18px,5vw,76px) 22px}.hero{display:flex;justify-content:space-between;align-items:center;margin-bottom:24px}.eyebrow{margin:0 0 9px}.hero h1{font:800 clamp(26px,3vw,38px) Manrope;margin:0;letter-spacing:-1.3px;color:var(--navy)}.subhead{color:var(--muted);font-size:13px;margin:9px 0 0}.clock-panel{text-align:right;display:flex;flex-direction:column;gap:4px}.clock-panel span{font-size:9px;letter-spacing:1.5px;color:var(--muted);font-weight:700}.clock-panel strong{font:700 23px Manrope}.clock-panel small{font-size:10px;color:var(--muted)}.alert-banner{display:flex;align-items:center;gap:13px;padding:15px 18px;border:1px solid #dce9e7;border-radius:11px;background:#edf7f5;margin-bottom:18px}.alert-banner.warning{background:#fff8e9;border-color:#f1dfb9}.alert-banner.critical,.alert-banner.error{background:#fff0ef;border-color:#f1c9c6}.alert-symbol{font-size:19px;color:var(--teal)}.alert-banner.warning .alert-symbol{color:var(--amber)}.alert-banner.critical .alert-symbol,.alert-banner.error .alert-symbol{color:var(--red)}.alert-banner strong{font:700 10px Manrope;letter-spacing:1.1px}.alert-banner p{margin:3px 0 0;font-size:12px}.alert-banner time{margin-left:auto;color:var(--muted);font-size:10px}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:13px;margin-bottom:18px}.stat-card,.panel{background:#fff;border:1px solid var(--line);border-radius:12px}.stat-card{padding:17px 19px}.stat-card span{font-size:11px;color:var(--muted)}.stat-card strong{display:block;font:800 27px Manrope;color:var(--navy);margin:6px 0 1px}.stat-card small{font-size:10px;color:#9aa8b1}.content-grid{display:grid;grid-template-columns:minmax(0,1.8fr) minmax(245px,.8fr);gap:16px;margin-bottom:17px}.panel{padding:20px}.section-heading{display:flex;align-items:center;justify-content:space-between;margin-bottom:17px}.section-heading h2,.instructions h2,.modal h2{font:800 19px Manrope;margin:0;color:var(--navy)}.section-heading .eyebrow{margin-bottom:5px}.legend{display:flex;gap:13px;flex-wrap:wrap}.legend span{font-size:9px;color:var(--muted);display:flex;align-items:center;gap:5px}.key{width:8px;height:8px;border-radius:3px}.key.available{background:#36a779}.key.occupied{background:#d36b67}.key.reserved{background:#d5a13f}.seat-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}.seat{border:1px solid var(--line);border-radius:9px;padding:12px;min-height:102px;position:relative;overflow:hidden}.seat:before{content:"";position:absolute;left:0;top:0;bottom:0;width:3px;background:#35a779}.seat.occupied:before{background:#d36b67}.seat.reserved:before{background:#d5a13f}.seat-head{display:flex;justify-content:space-between;align-items:center}.seat-code{font:800 14px Manrope}.seat-status{font-size:8px;text-transform:uppercase;letter-spacing:.8px;color:var(--green);font-weight:700}.seat.occupied .seat-status{color:var(--red)}.seat.reserved .seat-status{color:var(--amber)}.seat-zone{font-size:10px;color:var(--muted);margin:5px 0}.seat-member{font-size:10px;font-weight:600;overflow-wrap:anywhere}.seat-uid{font-size:9px;color:var(--muted);margin-top:3px}.seat-action{border:0;background:transparent;padding:5px 0 0;color:#287c72;font-size:9px;font-weight:700;cursor:pointer}.instructions{padding:22px}.instructions h2{margin-bottom:19px}.step{display:flex;gap:12px;margin:0 0 18px}.step>b{font:800 12px Manrope;color:var(--teal);background:#e8f4f2;width:28px;height:28px;border-radius:8px;display:grid;place-items:center;flex-shrink:0}.step strong{font-size:11px}.step p,.help-note p{font-size:10px;color:var(--muted);line-height:1.5;margin:4px 0 0}.help-note{border-top:1px solid var(--line);padding-top:15px;margin-top:3px}.help-note strong{font-size:10px}.events-panel{padding-bottom:8px}.live-pill{font-size:9px;color:var(--green);letter-spacing:1px;font-weight:700;display:flex;gap:6px;align-items:center}.live-pill i{height:6px;width:6px;border-radius:50%;background:#28a56e}.table-wrap{overflow:auto}table{width:100%;border-collapse:collapse;min-width:720px}th{text-align:left;font-size:8px;letter-spacing:1px;color:#9aa8b1;font-weight:700;padding:10px 9px;border-bottom:1px solid var(--line)}td{font-size:10px;padding:11px 9px;border-bottom:1px solid #f0f3f5;color:#506574}td:first-child{white-space:nowrap}.tag{padding:4px 7px;border-radius:5px;font-size:8px;font-weight:700;text-transform:uppercase;background:#edf5f1;color:var(--green)}.tag.denied,.tag.critical{background:#fff0ef;color:var(--red)}.tag.warning{background:#fff7e8;color:#ad791f}.loading{text-align:center;color:#9aa8b1;padding:20px}footer{display:flex;justify-content:space-between;padding:17px 2px;color:#9aa8b1;font-size:8px;letter-spacing:1.2px}.modal{position:fixed;inset:0;background:#102b3f88;display:grid;place-items:center;padding:20px;z-index:10}.modal.hidden{display:none}.modal-card{width:min(440px,100%);background:#fff;border-radius:14px;padding:26px;position:relative}.close{position:absolute;right:17px;top:13px;border:0;background:none;font-size:25px;color:var(--muted);cursor:pointer}.modal label{display:block;margin-top:20px;font-size:11px;font-weight:700}.modal input{display:block;width:100%;margin-top:7px;padding:11px;border:1px solid var(--line);border-radius:8px;font:13px \'DM Sans\'}.modal-help,.feedback{font-size:10px;color:var(--muted);line-height:1.5}.feedback{color:var(--red);min-height:15px}.manual-entry form{display:flex;gap:7px;margin-top:9px}.manual-entry-panel .manual-entry{margin-top:12px}.manual-entry input{min-width:0;flex:1;padding:9px;border:1px solid var(--line);border-radius:7px;font:11px \'DM Sans\'}.manual-entry button{border:0;border-radius:7px;background:var(--navy);color:#fff;padding:0 12px;font:600 10px \'DM Sans\';cursor:pointer}.manual-entry button:disabled{opacity:.55;cursor:wait}.seat-countdown{margin-left:auto;font:800 18px Manrope;color:var(--red);white-space:nowrap}\n@media(max-width:850px){.content-grid{grid-template-columns:1fr}.stats{grid-template-columns:repeat(2,1fr)}.live-indicators{gap:10px}.indicator{font-size:0}.indicator b{font-size:9px}.hero{gap:15px}.clock-panel{min-width:90px}}\n@media(max-width:520px){.topbar{padding:0 14px}.brand span{font-size:7px}.live-indicators{gap:8px}.admin-button{padding:8px}.shell{padding:23px 13px}.hero{align-items:flex-start}.clock-panel strong{font-size:17px}.subhead{max-width:260px;line-height:1.5}.seat-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.panel{padding:15px}.legend{gap:7px}.legend span{font-size:8px}}\n\n  </style>\n</head>\n<body>\n<header class="topbar">\n  <div class="brand-mark">SL</div>\n  <div class="brand"><strong>SMART LIBRARY</strong><span>ACCESS & SEAT MANAGEMENT</span></div>\n  <div class="live-indicators">\n    <span class="indicator"><i id="mqttDot" class="dot"></i> MQTT <b id="mqttText">Connecting</b></span>\n    <span class="indicator"><i id="dbDot" class="dot"></i> DATABASE <b id="dbText">Checking</b></span>\n    <button class="admin-button" id="adminButton">Admin actions</button>\n  </div>\n</header>\n\n<main class="shell">\n  <section class="hero">\n    <div>\n      <p class="eyebrow">LIBRARY ENTRANCE KIOSK</p>\n      <h1>Welcome to your study space.</h1>\n      <p class="subhead">Scan your library card at the entrance reader. Your seat status updates automatically.</p>\n    </div>\n    <div class="clock-panel"><span>LOCAL TIME</span><strong id="clock">--:--:--</strong><small id="today"></small></div>\n  </section>\n\n  <section id="alertBanner" class="alert-banner info">\n    <span class="alert-symbol">●</span><div><strong id="gateTitle">SYSTEM STATUS</strong><p id="gateMessage">Connecting to library services…</p></div>\n    <time id="gateTime"></time>\n  </section>\n\n  <section id="seatSelectionPrompt" class="alert-banner warning" style="display:none;margin-top:-4px">\n    <span class="alert-symbol">●</span><div><strong>CHOOSE YOUR SEAT</strong><p id="seatSelectionMessage">Your card has been verified. Select an available green seat below.</p></div>\n    <time id="seatCountdown" class="seat-countdown">5s</time>\n  </section>\n\n  <section class="stats">\n    <article class="stat-card"><span>Total seats</span><strong id="totalSeats">—</strong><small>Across all zones</small></article>\n    <article class="stat-card"><span>Available</span><strong id="availableSeats">—</strong><small>Ready to book</small></article>\n    <article class="stat-card"><span>Occupied / reserved</span><strong id="inUseSeats">—</strong><small>Currently assigned</small></article>\n    <article class="stat-card"><span>Availability</span><strong id="availabilityPct">—</strong><small>Live seat capacity</small></article>\n  </section>\n\n  <section class="content-grid">\n    <div class="panel seats-panel">\n      <div class="section-heading"><div><p class="eyebrow">LIVE FLOOR PLAN</p><h2>Seat availability</h2></div>\n        <div class="legend"><span><i class="key available"></i>Available</span><span><i class="key occupied"></i>Occupied</span><span><i class="key reserved"></i>Reserved</span></div>\n      </div>\n      <div id="seatGrid" class="seat-grid"><div class="loading">Loading seats…</div></div>\n    </div>\n    <aside class="panel manual-entry-panel">\n      <p class="eyebrow">ALTERNATIVE ACCESS</p><h2>RFID card not working?</h2>\n      <p class="manual-description">Enter your registered Member ID. The system checks it against the library membership database.</p>\n      <div class="manual-entry">\n        <form id="manualEntryForm">\n          <input id="manualMemberNo" type="text" maxlength="80" autocomplete="off" placeholder="Enter Member ID" required>\n          <button type="submit" id="manualEntryButton">Continue</button>\n        </form>\n        <p id="manualEntryFeedback" class="feedback" aria-live="polite"></p>\n      </div>\n    </aside>\n  </section>\n\n\n  <footer><span>SMART LIBRARY ACCESS SYSTEM</span><span>Live status refreshes automatically</span></footer>\n</main>\n\n<div id="adminModal" class="modal hidden" role="dialog" aria-modal="true" aria-labelledby="adminTitle">\n  <div class="modal-card">\n    <button class="close" id="closeModal" aria-label="Close">×</button>\n    <p class="eyebrow">RESTRICTED CONTROLS</p><h2 id="adminTitle">Seat management</h2>\n    <label>Admin token <input id="adminToken" type="password" autocomplete="off" placeholder="Enter ADMIN_TOKEN"></label>\n    <p class="modal-help">Admin actions are protected by the server-side ADMIN_TOKEN. Do not expose this token on a public kiosk.</p>\n    <div id="adminFeedback" class="feedback"></div>\n  </div>\n</div>\n<script>\nconst $ = (id) => document.getElementById(id);\nconst adminModal = $("adminModal");\nlet latestSeats = [];\n\nfunction updateClock() {\n  const now = new Date();\n  $("clock").textContent = now.toLocaleTimeString([], {hour12:false});\n  $("today").textContent = now.toLocaleDateString([], {weekday:"long",day:"numeric",month:"long",year:"numeric"});\n}\nsetInterval(updateClock, 1000); updateClock();\n\nfunction escapeHtml(value) {\n  return String(value ?? "").replace(/[&<>"\']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",\'"\':"&quot;","\'":"&#39;"}[c]));\n}\nfunction setIndicator(dotId, textId, online) {\n  $(dotId).className = `dot ${online ? "on" : "off"}`;\n  $(textId).textContent = online ? "ONLINE" : "OFFLINE";\n}\nasync function loadStatus() {\n  try {\n    const r = await fetch("/api/status");\n    const s = await r.json();\n    setIndicator("mqttDot","mqttText",s.mqtt);\n    setIndicator("dbDot","dbText",s.database);\n    if (s.gate) renderGate(s.gate);\n  } catch (_) {\n    setIndicator("mqttDot","mqttText",false);\n    setIndicator("dbDot","dbText",false);\n  }\n}\nfunction renderGate(gate) {\n  const banner = $("alertBanner");\n  banner.className = `alert-banner ${gate.kind || "info"}`;\n  $("gateTitle").textContent = gate.kind === "critical" ? "EMERGENCY ALERT" :\n    gate.kind === "error" ? "SYSTEM ERROR" : gate.kind === "warning" ? "ATTENTION" : "GATE STATUS";\n  $("gateMessage").textContent = gate.message || "System ready";\n  $("gateTime").textContent = gate.at ? new Date(gate.at).toLocaleTimeString() : "";\n}\nlet pendingMember = null;\nlet seatCountdownTimer = null;\nfunction renderSeats(seats, pending) {\n  latestSeats = seats;\n  pendingMember = pending || null;\n  const prompt = $("seatSelectionPrompt");\n  prompt.style.display = pendingMember ? "flex" : "none";\n  if (seatCountdownTimer) clearInterval(seatCountdownTimer);\n  if (pendingMember) {\n    $("seatSelectionMessage").textContent = `Welcome ${pendingMember.full_name}. Select an available green seat to continue.`;\n    const expiresAt = Number(pendingMember.expires_at);\n    const updateCountdown = () => {\n      const remaining = Math.max(0, expiresAt - Date.now() / 1000);\n      $("seatCountdown").textContent = `${Math.ceil(remaining)}s`;\n      if (remaining <= 0) {\n        clearInterval(seatCountdownTimer);\n        seatCountdownTimer = null;\n        pendingMember = null;\n        prompt.style.display = "none";\n        refreshDashboard();\n      }\n    };\n    seatCountdownTimer = setInterval(updateCountdown, 150);\n    updateCountdown();\n  }\n  $("seatGrid").innerHTML = seats.length ? seats.map(seat => {\n    const name = seat.member_name || (seat.status === "available" ? "Ready for booking" : "Assigned member");\n    const uid = seat.assigned_uid ? `UID ${escapeHtml(seat.assigned_uid)}` : "";\n    const action = seat.status === "available"\n      ? (pendingMember\n          ? `<button class="seat-action" data-select="${seat.id}">＋ Select this seat</button>`\n          : `<span class="seat-uid">Scan your card to select</span>`)\n      : `<span class="seat-uid">Currently assigned</span>`;\n    return `<article class="seat ${escapeHtml(seat.status)}">\n      <div class="seat-head"><strong class="seat-code">${escapeHtml(seat.seat_code)}</strong>\n      <span class="seat-status">${escapeHtml(seat.status)}</span></div>\n      <div class="seat-zone">${escapeHtml(seat.zone)}</div>\n      <div class="seat-member">${escapeHtml(name)}</div>\n      <div class="seat-uid">${uid}${seat.provisional ? " · passage pending" : ""}</div>\n      ${action}</article>`;\n  }).join("") : \'<div class="loading">No seats configured. Add seats in PostgreSQL.</div>\';\n  $("totalSeats").textContent = seats.length;\n  const available = seats.filter(s => s.status === "available").length;\n  const inUse = seats.length - available;\n  $("availableSeats").textContent = available;\n  $("inUseSeats").textContent = inUse;\n  $("availabilityPct").textContent = seats.length ? `${Math.round(available / seats.length * 100)}%` : "0%";\n}\nasync function refreshDashboard() {\n  try {\n    const r = await fetch("/api/dashboard");\n    if (!r.ok) throw new Error("Dashboard unavailable");\n    const data = await r.json();\n    renderSeats(data.seats, data.pending_member);\n  } catch (err) {\n    $("seatGrid").innerHTML = \'<div class="loading">Dashboard temporarily unavailable. Retrying…</div>\';\n  }\n}\nfunction getToken() {\n  return prompt("Enter the library admin token to perform this admin action:");\n}\nasync function adminPost(url, body={}) {\n  const token = getToken();\n  if (!token) return;\n  const response = await fetch(url, {method:"POST",headers:{"Content-Type":"application/json","X-Admin-Token":token},body:JSON.stringify(body)});\n  const result = await response.json().catch(()=>({}));\n  if (response.status === 401) {\n    alert("Invalid admin token. Please try again.");\n    return;\n  }\n  if (!response.ok) throw new Error(result.error || "Action failed");\n  await refreshDashboard();\n}\n$("seatGrid").addEventListener("click", async (event) => {\n  const select = event.target.closest("[data-select]");\n  const release = event.target.closest("[data-release]");\n  try {\n    if (select) {\n      select.disabled = true;\n      const response = await fetch(`/api/seats/${select.dataset.select}/select`, {\n        method:"POST", headers:{"Content-Type":"application/json"}, body:"{}"\n      });\n      const result = await response.json().catch(()=>({}));\n      if (!response.ok) throw new Error(result.error || "Seat selection failed");\n      await refreshDashboard();\n    } else if (release && confirm("Release this seat and make it available?")) {\n      await adminPost(`/api/seats/${release.dataset.release}/release`);\n    }\n  } catch (err) { alert(err.message); await refreshDashboard(); }\n});\n$("manualEntryForm").addEventListener("submit", async (event) => {\n  event.preventDefault();\n  const memberNo = $("manualMemberNo").value.trim();\n  const button = $("manualEntryButton");\n  const feedback = $("manualEntryFeedback");\n  if (!memberNo) return;\n  button.disabled = true;\n  feedback.style.color = "var(--muted)";\n  feedback.textContent = "Checking membership…";\n  try {\n    const response = await fetch("/api/manual-entry", {\n      method: "POST",\n      headers: {"Content-Type":"application/json"},\n      body: JSON.stringify({member_no: memberNo})\n    });\n    const result = await response.json().catch(() => ({}));\n    if (!response.ok) throw new Error(result.error || "Manual entry could not be processed.");\n    feedback.style.color = "var(--green)";\n    feedback.textContent = result.message || "Member verified. Select a seat within five seconds.";\n    $("manualMemberNo").value = "";\n    await refreshDashboard();\n  } catch (error) {\n    feedback.style.color = "var(--red)";\n    feedback.textContent = error.message;\n  } finally {\n    button.disabled = false;\n  }\n});\n$("adminButton").addEventListener("click", () => { window.location.href = "/admin"; });\n$("closeModal").addEventListener("click", () => adminModal.classList.add("hidden"));\nadminModal.addEventListener("click", e => { if (e.target === adminModal) adminModal.classList.add("hidden"); });\n$("adminToken").addEventListener("change", () => {\n  $("adminFeedback").textContent = "The token is not stored by this dashboard.";\n});\n\nconst events = new EventSource("/events");\nevents.onmessage = (event) => {\n  try {\n    const msg = JSON.parse(event.data);\n    if (msg.type === "gate") renderGate(msg.gate);\n    if (["refresh","status"].includes(msg.type)) { refreshDashboard(); loadStatus(); }\n  } catch (_) {}\n};\nevents.onerror = () => { /* EventSource automatically reconnects. */ };\nrefreshDashboard(); loadStatus();\nsetInterval(loadStatus, 8000);\nsetInterval(refreshDashboard, 20000);\n\n</script>\n</body></html>\n'


ADMIN_PAGE = '<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Smart Library | Admin</title>\n<style>\nbody{margin:0;background:#f4f7f8;color:#183346;font:14px Arial,sans-serif}.top{background:#102b3f;color:white;padding:22px 5%;display:flex;justify-content:space-between;align-items:center}.wrap{max-width:1200px;margin:28px auto;padding:0 18px}.panel{background:white;border:1px solid #e4ebef;border-radius:12px;padding:20px;margin:16px 0}.row{display:flex;gap:12px;align-items:center;flex-wrap:wrap}input,button{padding:10px 12px;border-radius:7px;border:1px solid #ccd8df}button{cursor:pointer;background:#176f68;color:white;border:0;font-weight:bold}.danger{background:#b93636}.muted{color:#718391}.alert{padding:16px;border-radius:9px;background:#eaf4ee}.alert.critical{background:#fff0ef;color:#a72e2e;font-weight:bold}table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:10px;border-bottom:1px solid #edf0f2;font-size:13px}.scroll{overflow:auto}#adminContent[hidden],#loginPanel[hidden]{display:none}.security-alert{background:#fff0ef;border:1px solid #efc4c1;color:#a72e2e;padding:13px 15px;border-radius:8px;margin:9px 0;font-weight:bold}.security-alert small{display:block;font-weight:normal;margin-top:5px;color:#8f3434}\n</style></head>\n<body><header class="top"><strong>SMART LIBRARY — ADMIN CONSOLE</strong><a href="/" style="color:white">Member dashboard</a></header><main class="wrap">\n<section id="loginPanel" class="panel"><h2>Administrator sign in</h2><p class="muted">Restricted interface. Admin access is verified by the Flask server.</p><div class="row"><input id="token" type="password" autocomplete="current-password" placeholder="Admin token"><button id="login">Sign in</button></div><p id="loginMessage" class="muted"></p></section>\n<div id="adminContent" hidden>\n<section id="emergencyBanner" class="alert">Loading emergency state…</section>\n<section class="panel"><h2>Security alerts</h2><div id="securityAlerts"><p class="muted">Loading alerts…</p></div></section>\n<section class="panel"><h2>Emergency system control</h2><p class="muted">Reset only after the emergency has been checked and cleared. The Arduino closes the gate only after it receives this authorized reset command.</p><button id="resetEmergency" class="danger">Reset emergency mode</button><p id="actionMessage" class="muted"></p></section>\n<section class="panel"><h2>Seat management</h2><div class="scroll"><table><thead><tr><th>Seat</th><th>Zone</th><th>Status</th><th>Member</th><th>Action</th></tr></thead><tbody id="seats"></tbody></table></div></section>\n<section class="panel"><h2>Members</h2><div class="scroll"><table><thead><tr><th>Member number</th><th>Name</th><th>Email</th><th>Status</th></tr></thead><tbody id="members"></tbody></table></div></section>\n<section class="panel"><h2>Activity history — access, seat and email events</h2><div class="scroll"><table><thead><tr><th>Time</th><th>Event</th><th>Member ID</th><th>Member</th><th>Email</th><th>UID</th><th>Seat</th><th>Outcome</th><th>Details</th></tr></thead><tbody id="logs"></tbody></table></div></section>\n<div class="row"><button id="refresh">Refresh</button><button id="logout" class="danger">Sign out</button></div>\n</div></main>\n<script>\nconst $=id=>document.getElementById(id);let adminToken="";let resetWaiting=false;\nfunction esc(v){return String(v??"").replace(/[&<>\\"\']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",\'"\':"&quot;","\'":"&#39;"}[c]));}\nasync function api(url,opts={}){opts.headers={...(opts.headers||{}),"X-Admin-Token":adminToken,"Content-Type":"application/json"};const r=await fetch(url,opts);const d=await r.json().catch(()=>({}));if(!r.ok)throw Error(d.error||"Request failed");return d;}\nasync function load(){const d=await api("/api/admin/dashboard");$("emergencyBanner").className="alert "+(d.emergency_active?"critical":"");$("emergencyBanner").textContent=d.emergency_active?(d.emergency_reset_pending?"FIRE EMERGENCY — RESET COMMAND SENT. Waiting for Arduino confirmation; emergency remains active.":"FIRE EMERGENCY — DOOR OPEN. Emergency mode is latched."):"Emergency mode is not active.";$("resetEmergency").disabled=!d.emergency_active||!!d.emergency_reset_pending;\nconst alerts=d.events.filter(e=>["tailgating_detected","unauthorized_buzzer"].includes(e.event_type));\n$("securityAlerts").innerHTML=alerts.length?alerts.slice(0,12).map(e=>`<div class="security-alert">${e.event_type==="tailgating_detected"?"TAILGATING DETECTED":"UNAUTHORIZED ENTRY — BUZZER ACTIVATED"}<small>${new Date(e.created_at).toLocaleString()} · ${esc(e.details||"Security event detected")}</small></div>`).join(""):\'<p class="muted">No tailgating or unauthorized-buzzer alerts recorded.</p>\';\n$("seats").innerHTML=d.seats.map(s=>`<tr><td>${esc(s.seat_code)}</td><td>${esc(s.zone)}</td><td>${esc(s.status)}</td><td>${esc(s.member_name||"—")}</td><td>${s.status!=="available"?`<button data-release="${s.id}">Release seat</button>`:"—"}</td></tr>`).join("");\n$("members").innerHTML=d.members.map(m=>`<tr><td>${esc(m.member_no)}</td><td>${esc(m.full_name)}</td><td>${esc(m.email||"—")}</td><td>${m.active?"Active":"Inactive"}</td></tr>`).join("");\n$("logs").innerHTML=d.events.map(e=>`<tr><td>${new Date(e.created_at).toLocaleString()}</td><td>${esc(e.event_type)}</td><td>${esc(e.member_no||"—")}</td><td>${esc(e.full_name||"—")}</td><td>${esc(e.email||"—")}</td><td>${esc(e.uid||"—")}</td><td>${esc(e.seat_code||"—")}</td><td>${esc(e.outcome)}</td><td>${esc(e.details||"")}</td></tr>`).join("")||"<tr><td colspan=9>No events</td></tr>";}\nasync function signIn(){adminToken=$("token").value.trim();if(!adminToken)return;try{await load();$("loginPanel").hidden=true;$("adminContent").hidden=false;}catch(e){$("loginMessage").textContent=e.message;adminToken="";$("token").value="";}}\n$("login").onclick=signIn;$("token").addEventListener("keydown",e=>{if(e.key==="Enter")signIn()});$("refresh").onclick=()=>load().catch(e=>alert(e.message));$("logout").onclick=()=>{adminToken="";$("token").value="";location.reload()};\n$("resetEmergency").onclick=async()=>{if(!confirm("Confirm that the emergency situation has been checked and cleared, and it is safe to reset the gate?"))return;const resetKey=prompt("Enter the emergency reset key:");if(!resetKey)return;try{$("resetEmergency").disabled=true;const r=await api("/api/admin/emergency/reset",{method:"POST",body:JSON.stringify({reset_key:resetKey})});$("actionMessage").textContent=r.message;resetWaiting=true;await load()}catch(e){$("actionMessage").textContent=e.message;$("resetEmergency").disabled=false}};\n$("seats").onclick=async e=>{const b=e.target.closest("[data-release]");if(!b||!confirm("Release this seat?"))return;try{await api(`/api/seats/${b.dataset.release}/release`,{method:"POST",body:"{}"});await load()}catch(err){alert(err.message)}};\n// No token is restored from storage. Every page load requires a fresh sign-in.\nsetInterval(()=>{if(!$("adminContent").hidden)load().catch(()=>{});},2000);\n</script></body></html>'

_schema_ready = False
_schema_lock = threading.Lock()
def initialize_database():
    global _schema_ready
    if _schema_ready:
        return True
    with _schema_lock:
        if _schema_ready:
            return True
        with db_connect() as conn:
            with conn.cursor() as cur:
                cur.execute(SCHEMA_SQL)
                cur.execute("INSERT INTO members(member_no,full_name,email) VALUES (%s,%s,%s) ON CONFLICT(member_no) DO NOTHING", ("LIB-1001", "Demo Member", "demo@example.test"))
                cur.execute("INSERT INTO cards(uid,member_id) SELECT %s,id FROM members WHERE member_no=%s ON CONFLICT(uid) DO NOTHING", ("62 25 63 5C", "LIB-1001"))
                for code, zone in [("A01", "Quiet Zone"), ("A02", "Quiet Zone"), ("A03", "Quiet Zone"), ("B01", "Reading Zone"), ("B02", "Reading Zone"), ("C01", "Computer Zone")]:
                    cur.execute("INSERT INTO seats(seat_code,zone) VALUES(%s,%s) ON CONFLICT(seat_code) DO NOTHING", (code, zone))
                cur.execute("UPDATE seats SET zone='Reading Zone' WHERE LOWER(BTRIM(zone)) IN ('group study','group study zone')")
            conn.commit()
        _schema_ready = True
    log.info("Database schema is ready")
    return True

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(threadName)s %(message)s",
)
log = logging.getLogger("library-kiosk")

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "development-only-change-this")
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://library_user:CHANGE_THIS_PASSWORD@127.0.0.1:5432/smart_library")
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "").strip()
ADMIN_RESET_KEY = os.getenv("ADMIN_RESET_KEY", "").strip()
MQTT_HOST = os.getenv("MQTT_HOST", "10.54.179.144")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USERNAME = os.getenv("MQTT_USERNAME", "")
MQTT_PASSWORD = os.getenv("MQTT_PASSWORD", "")
MQTT_CLIENT_ID = os.getenv("MQTT_CLIENT_ID", "LibraryKioskFlask")
MQTT_KEEPALIVE = int(os.getenv("MQTT_KEEPALIVE", "30"))
MQTT_QOS = int(os.getenv("MQTT_QOS", "1"))
SCAN_DEBOUNCE = int(os.getenv("SCAN_DEBOUNCE_SECONDS", "3"))
SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USERNAME = os.getenv("SMTP_USERNAME", "").strip()
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM_EMAIL = os.getenv("SMTP_FROM_EMAIL", SMTP_USERNAME).strip()
SMTP_USE_TLS = os.getenv("SMTP_USE_TLS", "true").strip().lower() in {"1", "true", "yes", "on"}
SMTP_USE_SSL = os.getenv("SMTP_USE_SSL", "false").strip().lower() in {"1", "true", "yes", "on"}

TOPIC_ENTRY = "library/rfid/entry"
TOPIC_EXIT = "library/rfid/exit"
TOPIC_TIMEOUT = "library/door/timeout"
TOPIC_PASSAGE_SUCCESS = "library/door/passage/success"
TOPIC_EMERGENCY = "library/door/emergency"
TOPIC_ALERT = "library/door/alert"
TOPIC_CONTROL = "library/door/control"
SUBSCRIPTIONS = [(TOPIC_ENTRY, MQTT_QOS), (TOPIC_EXIT, MQTT_QOS),
                 (TOPIC_TIMEOUT, MQTT_QOS), (TOPIC_PASSAGE_SUCCESS, MQTT_QOS),
                 (TOPIC_EMERGENCY, MQTT_QOS), (TOPIC_ALERT, MQTT_QOS)]

mqtt_client = None
mqtt_connected = threading.Event()
mqtt_state_lock = threading.Lock()
mqtt_last_error = None
db_state_lock = threading.Lock()
db_ok = False
subscribers = set()
subscribers_lock = threading.Lock()
gate_state = {"kind": "info", "message": "System starting", "at": None}
gate_state_lock = threading.Lock()
emergency_state_lock = threading.Lock()
emergency_active = False
emergency_reset_pending = False
emergency_reset_requested_at = 0.0

# One active entrance-kiosk selection at a time. Expires automatically.
pending_entry = None
pending_entry_lock = threading.Lock()
PENDING_ENTRY_TTL_SECONDS = 5


@contextmanager
def db_connect():
    """Yield a short-lived PostgreSQL connection and always close it."""
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")
    conn = psycopg2.connect(DATABASE_URL, connect_timeout=5)
    conn.autocommit = False
    try:
        yield conn
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def normalize_uid(raw):
    """Return uppercase, single-space-separated UID bytes, or None."""
    value = str(raw or "").strip().upper()
    value = re.sub(r"\s+", " ", value)
    if not value or not re.fullmatch(r"[0-9A-F]{2}(?: [0-9A-F]{2})*", value):
        return None
    return value


def set_gate(kind, message):
    with gate_state_lock:
        gate_state.update(kind=kind, message=message,
                          at=datetime.now(timezone.utc).isoformat())
    broadcast({"type": "gate", "gate": gate_state.copy()})


def broadcast(payload):
    data = json.dumps(payload, default=str)
    stale = []
    with subscribers_lock:
        for q in list(subscribers):
            try:
                q.put_nowait(data)
            except queue.Full:
                stale.append(q)
        for q in stale:
            subscribers.discard(q)


def require_admin(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        expected = ADMIN_TOKEN
        supplied = request.headers.get("X-Admin-Token", "")
        if not expected:
            return jsonify(error="Admin access is disabled until ADMIN_TOKEN is configured in the .env file."), 503
        if not supplied or not __import__("hmac").compare_digest(supplied, expected):
            return jsonify(error="Admin authentication required or token is invalid."), 401
        return fn(*args, **kwargs)
    return wrapper


def db_log(cur, event_type, uid=None, member_id=None, seat_id=None,
           outcome="info", details=None):
    cur.execute(
        """INSERT INTO access_logs(event_type, uid, member_id, seat_id, outcome, details)
           VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
        (event_type, uid, member_id, seat_id, outcome, details),
    )
    return cur.fetchone()["id"]


def format_duration(total_seconds):
    total_seconds = max(0, int(total_seconds or 0))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours} hour" + ("s" if hours != 1 else ""))
    if minutes or hours:
        parts.append(f"{minutes} minute" + ("s" if minutes != 1 else ""))
    if not hours and seconds:
        parts.append(f"{seconds} second" + ("s" if seconds != 1 else ""))
    return " ".join(parts) or "less than a second"


def display_timestamp(value):
    if value is None:
        return "Not available"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone().strftime("%d %b %Y, %I:%M:%S %p %Z")


def log_email_result(event_type, member_id, seat_id, uid, outcome, details):
    try:
        with db_connect() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                db_log(cur, event_type, uid, member_id, seat_id, outcome, details)
                conn.commit()
        broadcast({"type": "refresh"})
    except Exception:
        log.exception("Could not record email notification activity")


def send_member_email_async(member, seat_code, event_type, entry_at=None,
                            exit_at=None, duration_text=None, duration_seconds=None):
    """Send email away from the MQTT callback and record its result for admins."""
    email = (member.get("email") or "").strip()
    member_id = member.get("id")
    uid = member.get("uid")
    seat_id = member.get("seat_id")
    member_name = member.get("full_name") or "Library member"
    member_no = member.get("member_no") or "Not available"

    if not email:
        log_email_result("email_notification_skipped", member_id, seat_id, uid,
                         "warning", "No email address is registered for this member.")
        return
    if not SMTP_HOST or not SMTP_FROM_EMAIL or (SMTP_USERNAME and not SMTP_PASSWORD):
        log_email_result("email_notification_skipped", member_id, seat_id, uid,
                         "warning", "Email not sent: SMTP settings are incomplete in the .env file.")
        return

    def worker():
        try:
            message = EmailMessage()
            message["From"] = SMTP_FROM_EMAIL
            message["To"] = email
            if event_type == "seat_allocation_confirmation":
                message["Subject"] = "Smart Library — Seat Allocation Confirmation"
                body = (
                    f"Hello {member_name},\n\n"
                    "Your library entry has been confirmed and your seat has been allocated.\n\n"
                    f"Member ID: {member_no}\n"
                    f"Seat number: {seat_code}\n"
                    f"Entry date and time: {display_timestamp(entry_at)}\n\n"
                    "Please use the exit RFID reader when leaving the library.\n\n"
                    "Thank you,\nSmart Library"
                )
            else:
                message["Subject"] = "Smart Library — Exit Confirmation"
                body = (
                    f"Hello {member_name},\n\n"
                    "Your library exit has been confirmed and your seat is now available.\n\n"
                    f"Member ID: {member_no}\n"
                    f"Seat number: {seat_code}\n"
                    f"Entry date and time: {display_timestamp(entry_at)}\n"
                    f"Exit date and time: {display_timestamp(exit_at)}\n"
                    f"Total time in library: {duration_text or format_duration(duration_seconds)}\n\n"
                    "Thank you for visiting,\nSmart Library"
                )
            message.set_content(body)

            if SMTP_USE_SSL:
                with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=20) as server:
                    if SMTP_USERNAME:
                        server.login(SMTP_USERNAME, SMTP_PASSWORD)
                    server.send_message(message)
            else:
                with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as server:
                    if SMTP_USE_TLS:
                        server.starttls()
                    if SMTP_USERNAME:
                        server.login(SMTP_USERNAME, SMTP_PASSWORD)
                    server.send_message(message)

            log_email_result("email_notification_sent", member_id, seat_id, uid,
                             "allowed", f"{event_type} email sent to {email}.")
        except Exception as exc:
            log.exception("Email notification failed for member %s", member_no)
            log_email_result("email_notification_failed", member_id, seat_id, uid,
                             "warning", f"Email to {email} failed: {type(exc).__name__}: {exc}")

    threading.Thread(target=worker, name="library-email", daemon=True).start()


def is_duplicate(cur, uid, direction):
    cur.execute(
        """SELECT last_seen FROM scan_guard
           WHERE uid=%s AND direction=%s FOR UPDATE""", (uid, direction)
    )
    row = cur.fetchone()
    if row and (datetime.now(timezone.utc) - row["last_seen"]).total_seconds() < SCAN_DEBOUNCE:
        return True
    cur.execute(
        """INSERT INTO scan_guard(uid,direction,last_seen) VALUES(%s,%s,NOW())
           ON CONFLICT(uid,direction) DO UPDATE SET last_seen=EXCLUDED.last_seen""",
        (uid, direction),
    )
    return False


def publish_control(payload):
    client = mqtt_client
    if client is None or not mqtt_connected.is_set():
        log.warning("Cannot publish %s: MQTT is offline", payload)
        return False
    info = client.publish(TOPIC_CONTROL, payload, qos=MQTT_QOS, retain=False)
    try:
        info.wait_for_publish(timeout=3)
        return info.rc == mqtt.MQTT_ERR_SUCCESS and info.is_published()
    except Exception:
        log.exception("MQTT publish failed")
        return False


def process_entry(raw_uid, source="RFID", bypass_duplicate=False):
    """Validate an entry UID, then handle an existing reservation or seat selection."""
    global pending_entry
    uid = normalize_uid(raw_uid)
    if not uid:
        log.warning("Rejected malformed entry UID: %r", raw_uid)
        return {"ok": False, "error": "The registered RFID UID is invalid."}
    try:
        with db_connect() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                if not bypass_duplicate and is_duplicate(cur, uid, "entry"):
                    conn.commit()
                    log.info("Duplicate entry scan suppressed: %s", uid)
                    return {"ok": False, "duplicate": True, "error": "This entry scan was already processed."}
                cur.execute(
                    """SELECT m.id, m.member_no, m.full_name, m.active,
                              c.active AS card_active
                       FROM cards c JOIN members m ON m.id=c.member_id
                       WHERE c.uid=%s FOR UPDATE OF m,c""", (uid,)
                )
                member = cur.fetchone()
                if not member or not member["active"] or not member["card_active"]:
                    db_log(cur, "entry", uid, outcome="denied",
                           details=f"Unknown or inactive card/member ({source})")
                    conn.commit()
                    set_gate("warning", "Access denied: registered member or RFID card is inactive.")
                    broadcast({"type": "refresh"})
                    return {"ok": False, "error": "This member or registered RFID card is inactive."}

                cur.execute(
                    "SELECT id, seat_code, status FROM seats WHERE member_id=%s FOR UPDATE",
                    (member["id"],)
                )
                existing_seat = cur.fetchone()
                if existing_seat:
                    if existing_seat["status"] == "reserved":
                        cur.execute(
                            """UPDATE seats SET status='occupied', assigned_uid=%s,
                               provisional=TRUE, assigned_at=NOW(), updated_at=NOW()
                               WHERE id=%s""", (uid, existing_seat["id"])
                        )
                        db_log(cur, "entry", uid, member["id"], existing_seat["id"],
                               "allowed", f"Existing reservation activated ({source}); awaiting IR entry passage")
                        conn.commit()
                        published = publish_control(f"UNLOCK|ENTRY|{uid}")
                        set_gate("success" if published else "warning",
                                 f"Welcome {member['full_name']}. Your reserved seat is {existing_seat['seat_code']}." +
                                 ("" if published else " (MQTT command not delivered)"))
                        broadcast({"type": "refresh"})
                        return {"ok": bool(published), "reserved": True,
                                "message": f"Your reserved seat is {existing_seat['seat_code']}."}
                    db_log(cur, "entry", uid, member["id"], existing_seat["id"],
                           "warning", "Entry scan received for member who already has an occupied seat")
                    conn.commit()
                    set_gate("warning", f"{member['full_name']} already has an occupied seat ({existing_seat['seat_code']}).")
                    broadcast({"type": "refresh"})
                    return {"ok": False, "error": f"You already have an occupied seat ({existing_seat['seat_code']})."}

                cur.execute("SELECT id FROM seats WHERE status='available' LIMIT 1")
                available = cur.fetchone()
                if not available:
                    db_log(cur, "entry", uid, member["id"], outcome="denied",
                           details="No available seats")
                    conn.commit()
                    set_gate("warning", "No available seats. Entry cannot be authorised.")
                    broadcast({"type": "refresh"})
                    return {"ok": False, "error": "No available seats. Entry cannot be authorised."}

                db_log(cur, "entry", uid, member["id"], outcome="info",
                       details=f"Member verified via {source}; waiting for seat selection")
                conn.commit()

        now = time.time()
        with pending_entry_lock:
            pending_entry = {
                "uid": uid,
                "member_id": member["id"],
                "member_no": member["member_no"],
                "full_name": member["full_name"],
                "source": source,
                "created_at": now,
                "expires_at": now + PENDING_ENTRY_TTL_SECONDS,
            }
        set_gate("success", f"Member verified. Welcome {member['full_name']} — please select a seat within five seconds.")
        broadcast({"type": "refresh"})
        return {"ok": True, "pending": True,
                "message": "Member verified. Select an available seat within five seconds."}
    except Exception:
        log.exception("Entry processing failed for %s", uid)
        set_gate("error", "Entry processing/database error")
        try:
            publish_control("DENIED")
        except Exception:
            pass
        return {"ok": False, "error": "Entry processing/database error."}


def parse_passage_payload(raw_payload):
    """Read direction-tagged passage messages; legacy UID-only means ENTRY."""
    raw = str(raw_payload or "").strip()
    if "|" in raw:
        direction, raw_uid = raw.split("|", 1)
        direction = direction.strip().upper()
    else:
        direction, raw_uid = "ENTRY", raw
    if direction not in {"ENTRY", "EXIT"}:
        return None, None
    return direction, normalize_uid(raw_uid)


def process_exit(raw_uid):
    uid = normalize_uid(raw_uid)
    if not uid:
        log.warning("Rejected malformed exit UID: %r", raw_uid)
        return

    control = "DENIED"
    message = "Exit card not recognised"
    try:
        with db_connect() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                if is_duplicate(cur, uid, "exit"):
                    conn.commit()
                    return

                cur.execute(
                    """SELECT m.id, m.full_name, m.active, c.active AS card_active
                       FROM cards c JOIN members m ON m.id=c.member_id
                       WHERE c.uid=%s FOR UPDATE OF m,c""", (uid,)
                )
                member = cur.fetchone()

                if not member or not member["active"] or not member["card_active"]:
                    db_log(cur, "exit", uid,
                           member["id"] if member else None,
                           outcome="denied",
                           details="Unknown or inactive member/card")
                    message = f"Exit denied: card/member is not active ({uid})"
                else:
                    cur.execute(
                        """SELECT id, seat_code, status, provisional
                           FROM seats WHERE member_id=%s FOR UPDATE""",
                        (member["id"],)
                    )
                    seat = cur.fetchone()

                    if not seat or seat["status"] != "occupied":
                        db_log(cur, "exit", uid, member["id"],
                               seat["id"] if seat else None, "denied",
                               "Exit denied: member has no confirmed occupied seat")
                        message = f"Exit denied: no confirmed occupied seat for {member['full_name']}"
                    else:
                        # Do not release the seat here. Wait for Arduino's IR confirmation.
                        db_log(cur, "exit", uid, member["id"], seat["id"],
                               "allowed", "Exit RFID accepted; awaiting IR passage confirmation")
                        control = "UNLOCK"
                        message = (f"Exit authorised: {member['full_name']} — "
                                   f"seat {seat['seat_code']} remains occupied until passage is confirmed")
                conn.commit()

        published = publish_control(f"UNLOCK|EXIT|{uid}" if control == "UNLOCK" else control)
        set_gate("success" if control == "UNLOCK" and published else "warning",
                 message + ("" if published or control == "DENIED" else " (MQTT command not delivered)"))
        broadcast({"type": "refresh"})
    except Exception:
        log.exception("Exit processing failed for %s", uid)
        set_gate("error", "Exit processing/database error")
        try:
            publish_control("DENIED")
        except Exception:
            pass


def process_timeout(raw_payload):
    direction, uid = parse_passage_payload(raw_payload)
    if not direction:
        log.warning("Ignored malformed passage timeout payload: %r", raw_payload)
        return

    try:
        with db_connect() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                seat = None
                if uid:
                    cur.execute(
                        """SELECT id, seat_code, member_id, provisional
                           FROM seats WHERE assigned_uid=%s
                           FOR UPDATE""", (uid,)
                    )
                    seat = cur.fetchone()

                if direction == "ENTRY" and seat and seat["provisional"]:
                    cur.execute(
                        """UPDATE seats SET status='available', member_id=NULL,
                           assigned_uid=NULL, provisional=FALSE, assigned_at=NULL,
                           updated_at=NOW() WHERE id=%s""", (seat["id"],)
                    )
                    details = "Entry passage timeout; provisional seat released"
                    seat_message = f" — provisional seat {seat['seat_code']} released"
                elif direction == "EXIT":
                    # An exit timeout means the person did not cross the IR beam.
                    # Keep their occupied seat and membership assignment unchanged.
                    details = "Exit passage timeout; member remains inside and seat remains occupied"
                    seat_message = (f" — seat {seat['seat_code']} remains occupied"
                                    if seat else " — no seat assignment changed")
                else:
                    details = "Entry passage timeout; no matching provisional seat"
                    seat_message = " — no matching provisional seat"

                db_log(cur, f"{direction.lower()}_timeout", uid,
                       seat["member_id"] if seat else None,
                       seat["id"] if seat else None, "warning", details)
                conn.commit()

        if direction == "EXIT":
            set_gate("warning", f"Exit not completed for {uid or 'unknown UID'}{seat_message}")
        else:
            set_gate("warning", f"Entry passage timeout for {uid or 'unknown UID'}{seat_message}")
        broadcast({"type": "refresh"})
    except Exception:
        log.exception("Passage timeout processing failed")


def process_passage_success(raw_payload):
    direction, uid = parse_passage_payload(raw_payload)
    if not direction or not uid:
        log.warning("Ignored malformed passage success payload: %r", raw_payload)
        return

    email_job = None
    try:
        with db_connect() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """SELECT s.id, s.seat_code, s.member_id, s.provisional, s.status,
                              s.assigned_at, m.member_no, m.full_name, m.email
                       FROM seats s LEFT JOIN members m ON m.id=s.member_id
                       WHERE s.assigned_uid=%s FOR UPDATE OF s""", (uid,)
                )
                seat = cur.fetchone()

                if direction == "ENTRY":
                    if seat and seat["status"] == "occupied":
                        if seat["provisional"]:
                            cur.execute(
                                "UPDATE seats SET provisional=FALSE, updated_at=NOW() WHERE id=%s",
                                (seat["id"],)
                            )
                        cur.execute(
                            """SELECT id FROM member_visits
                               WHERE member_id=%s AND exit_at IS NULL
                               ORDER BY entry_at DESC LIMIT 1 FOR UPDATE""",
                            (seat["member_id"],)
                        )
                        active_visit = cur.fetchone()
                        if not active_visit:
                            cur.execute(
                                """INSERT INTO member_visits(member_id,seat_id,uid,entry_at)
                                   VALUES(%s,%s,%s,NOW()) RETURNING entry_at""",
                                (seat["member_id"], seat["id"], uid)
                            )
                            visit = cur.fetchone()
                            email_job = {
                                "member": {"id": seat["member_id"], "member_no": seat["member_no"],
                                           "full_name": seat["full_name"], "email": seat["email"],
                                           "uid": uid, "seat_id": seat["id"]},
                                "seat_code": seat["seat_code"],
                                "event_type": "seat_allocation_confirmation",
                                "entry_at": visit["entry_at"],
                            }
                            details = "Entry IR passage confirmed; seat occupancy finalised and visit session started"
                            outcome = "allowed"
                        else:
                            details = "Duplicate entry passage confirmation received; existing visit session retained"
                            outcome = "info"
                    else:
                        details = "Entry IR passage confirmed but no occupied seat matched this UID"
                        outcome = "warning"
                    db_log(cur, "entry_passage", uid,
                           seat["member_id"] if seat else None,
                           seat["id"] if seat else None, outcome, details)
                    message = (f"Entry passage confirmed for {uid}" +
                               (f" — seat {seat['seat_code']} is occupied" if seat else ""))

                else:  # EXIT
                    if seat and seat["status"] == "occupied":
                        cur.execute(
                            """SELECT id,entry_at FROM member_visits
                               WHERE member_id=%s AND exit_at IS NULL
                               ORDER BY entry_at DESC LIMIT 1 FOR UPDATE""",
                            (seat["member_id"],)
                        )
                        visit = cur.fetchone()
                        if visit:
                            cur.execute(
                                """UPDATE member_visits
                                   SET exit_at=NOW(),
                                       duration_seconds=GREATEST(0, EXTRACT(EPOCH FROM (NOW()-entry_at))::BIGINT)
                                   WHERE id=%s
                                   RETURNING entry_at,exit_at,duration_seconds""",
                                (visit["id"],)
                            )
                            completed_visit = cur.fetchone()
                            duration_seconds = completed_visit["duration_seconds"]
                            duration_label = format_duration(duration_seconds)
                            email_job = {
                                "member": {"id": seat["member_id"], "member_no": seat["member_no"],
                                           "full_name": seat["full_name"], "email": seat["email"],
                                           "uid": uid, "seat_id": seat["id"]},
                                "seat_code": seat["seat_code"],
                                "event_type": "exit_confirmation",
                                "entry_at": completed_visit["entry_at"],
                                "exit_at": completed_visit["exit_at"],
                                "duration_seconds": duration_seconds,
                                "duration_text": duration_label,
                            }
                            details = f"Exit IR passage confirmed; seat released. Total library time: {duration_label}"
                        else:
                            # Existing occupants from before visit tracking was enabled may not have a session row.
                            entry_at = seat["assigned_at"]
                            duration_seconds = None
                            duration_label = "Unavailable (visit tracking was not active at entry)"
                            if entry_at:
                                cur.execute("SELECT GREATEST(0, EXTRACT(EPOCH FROM (NOW()-%s))::BIGINT) AS seconds",
                                            (entry_at,))
                                duration_seconds = cur.fetchone()["seconds"]
                                duration_label = format_duration(duration_seconds)
                            email_job = {
                                "member": {"id": seat["member_id"], "member_no": seat["member_no"],
                                           "full_name": seat["full_name"], "email": seat["email"],
                                           "uid": uid, "seat_id": seat["id"]},
                                "seat_code": seat["seat_code"],
                                "event_type": "exit_confirmation",
                                "entry_at": entry_at,
                                "exit_at": datetime.now(timezone.utc),
                                "duration_seconds": duration_seconds,
                                "duration_text": duration_label,
                            }
                            details = f"Exit IR passage confirmed; seat released. Estimated time since seat assignment: {duration_label}"
                        cur.execute(
                            """UPDATE seats SET status='available', member_id=NULL,
                               assigned_uid=NULL, provisional=FALSE, assigned_at=NULL,
                               updated_at=NOW() WHERE id=%s""", (seat["id"],)
                        )
                        db_log(cur, "exit_passage", uid, seat["member_id"],
                               seat["id"], "allowed", details)
                        message = f"Exit passage confirmed for {uid} — seat {seat['seat_code']} is now available"
                    else:
                        db_log(cur, "exit_passage", uid,
                               seat["member_id"] if seat else None,
                               seat["id"] if seat else None, "warning",
                               "Exit IR passage confirmed but no occupied seat matched this UID")
                        message = f"Exit passage confirmed for {uid}; no matching occupied seat was released"
                conn.commit()

        if email_job:
            send_member_email_async(**email_job)
        set_gate("success", message)
        broadcast({"type": "refresh"})
    except Exception:
        log.exception("Passage success processing failed for %s (%s)", uid, direction)
        set_gate("error", "Passage confirmation/database update failed")


def process_emergency(payload):
    global emergency_active, emergency_reset_pending, emergency_reset_requested_at, pending_entry
    state = str(payload or "").strip().upper()
    if state == "TRIGGERED":
        with emergency_state_lock:
            already_active = emergency_active
            emergency_active = True
            emergency_reset_pending = False
            emergency_reset_requested_at = 0.0
        if not already_active:
            with pending_entry_lock:
                cancelled_pending = dict(pending_entry) if pending_entry else None
                pending_entry = None
            try:
                with db_connect() as conn:
                    with conn.cursor(cursor_factory=RealDictCursor) as cur:
                        cur.execute("""SELECT id, member_id, assigned_uid, seat_code
                                         FROM seats WHERE status='occupied' FOR UPDATE""")
                        occupied = cur.fetchall()
                        for seat in occupied:
                            db_log(cur, "emergency_seat_release", seat["assigned_uid"],
                                   seat["member_id"], seat["id"], "warning",
                                   "Seat automatically made available when emergency mode activated")
                        cur.execute("""UPDATE seats SET status='available', member_id=NULL,
                                       assigned_uid=NULL, provisional=FALSE, assigned_at=NULL,
                                       updated_at=NOW() WHERE status='occupied'""")
                        db_log(cur, "emergency", outcome="critical",
                               details=f"Emergency button activated; gate latched open; {len(occupied)} occupied seat(s) released")
                        if cancelled_pending:
                            db_log(cur, "entry_cancelled_emergency", cancelled_pending["uid"],
                                   cancelled_pending["member_id"], outcome="warning",
                                   details="Pending seat selection cancelled because emergency mode activated")
                        conn.commit()
            except Exception:
                log.exception("Emergency activation seat release/audit transaction failed")
        set_gate("critical", "FIRE EMERGENCY — DOOR OPEN. Occupied seats have been released; emergency mode remains latched until an authorized reset.")
    elif state == "RESET":
        with emergency_state_lock:
            emergency_active = False
            emergency_reset_pending = False
            emergency_reset_requested_at = 0.0
        set_gate("success", "Arduino confirmed the emergency reset. Gate returned to normal operation.")
    else:
        log.warning("Unknown emergency state received: %r", payload)
    broadcast({"type": "emergency", "active": emergency_active, "state": state})
    broadcast({"type": "refresh"})


def process_security_alert(payload):
    alert = str(payload or "").strip().upper()
    if alert not in {"TAILGATING", "UNAUTHORIZED_BUZZER"}:
        log.warning("Unknown security alert received: %r", payload)
        return
    try:
        with db_connect() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                if alert == "TAILGATING":
                    db_log(cur, "tailgating_detected", outcome="critical",
                           details="IR beam detected a closed-door breach; buzzer activated")
                    db_log(cur, "unauthorized_buzzer", outcome="critical",
                           details="Buzzer activated following an unauthorized passage attempt")
                else:
                    db_log(cur, "unauthorized_buzzer", outcome="critical",
                           details="Arduino reported an unauthorized-entry buzzer event")
                conn.commit()
        broadcast({"type": "security_alert", "event": alert})
        broadcast({"type": "refresh"})
    except Exception:
        log.exception("Could not record Arduino security alert: %s", alert)


def on_connect(client, userdata, flags, reason_code, properties):
    global mqtt_last_error
    if reason_code == 0:
        mqtt_connected.set()
        mqtt_last_error = None
        log.info("Connected to MQTT broker %s:%s", MQTT_HOST, MQTT_PORT)
        client.subscribe(SUBSCRIPTIONS)
        broadcast({"type": "status"})
    else:
        mqtt_connected.clear()
        mqtt_last_error = str(reason_code)
        log.error("MQTT connection rejected: %s", reason_code)
        broadcast({"type": "status"})


def on_disconnect(client, userdata, disconnect_flags, reason_code, properties):
    mqtt_connected.clear()
    log.warning("MQTT disconnected: %s", reason_code)
    broadcast({"type": "status"})


def on_message(client, userdata, msg):
    try:
        payload = msg.payload.decode("utf-8", errors="replace").strip()
        log.info("MQTT received %s: %s", msg.topic, payload)
        if msg.topic == TOPIC_ENTRY:
            process_entry(payload)
        elif msg.topic == TOPIC_EXIT:
            process_exit(payload)
        elif msg.topic == TOPIC_TIMEOUT:
            process_timeout(payload)
        elif msg.topic == TOPIC_PASSAGE_SUCCESS:
            process_passage_success(payload)
        elif msg.topic == TOPIC_EMERGENCY:
            process_emergency(payload)
        elif msg.topic == TOPIC_ALERT:
            process_security_alert(payload)
    except Exception:
        log.exception("MQTT message handler failed")


def mqtt_worker():
    global mqtt_client, mqtt_last_error
    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=MQTT_CLIENT_ID,
        clean_session=True,
        protocol=mqtt.MQTTv311,
    )
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    if MQTT_USERNAME:
        client.username_pw_set(MQTT_USERNAME, MQTT_PASSWORD)
    mqtt_client = client
    while True:
        try:
            log.info("Connecting MQTT to %s:%s", MQTT_HOST, MQTT_PORT)
            client.connect(MQTT_HOST, MQTT_PORT, MQTT_KEEPALIVE)
            client.loop_forever(retry_first_connection=True)
        except Exception as exc:
            mqtt_connected.clear()
            mqtt_last_error = str(exc)
            log.exception("MQTT worker connection error")
            broadcast({"type": "status"})
            time.sleep(3)


def db_health_worker():
    global db_ok
    while True:
        healthy = False
        try:
            initialize_database()
            with db_connect() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    healthy = cur.fetchone()[0] == 1
        except Exception:
            log.exception("Database health check failed")
        with db_state_lock:
            changed = db_ok != healthy
            db_ok = healthy
        if changed:
            broadcast({"type": "status"})
        time.sleep(5)


def pending_entry_expiry_worker():
    """Expire an unselected seat prompt after five seconds, even without a browser refresh."""
    global pending_entry
    while True:
        expired = None
        with pending_entry_lock:
            if pending_entry and time.time() >= pending_entry.get(
                "expires_at", pending_entry["created_at"] + PENDING_ENTRY_TTL_SECONDS
            ):
                expired = dict(pending_entry)
                pending_entry = None

        if expired:
            try:
                with db_connect() as conn:
                    with conn.cursor(cursor_factory=RealDictCursor) as cur:
                        db_log(cur, "entry_selection_timeout", expired["uid"],
                               expired["member_id"], outcome="warning",
                               details="Member did not select a seat within five seconds; pending entry cleared")
                        conn.commit()
            except Exception:
                log.exception("Could not record seat-selection timeout")
            set_gate("warning", f"Seat selection timed out for {expired['full_name']}. Please scan your card or enter your Member ID again.")
            broadcast({"type": "refresh"})

        time.sleep(0.2)


def start_background_workers():
    if not getattr(app, "_workers_started", False):
        app._workers_started = True
        threading.Thread(target=mqtt_worker, name="mqtt-worker", daemon=True).start()
        threading.Thread(target=db_health_worker, name="db-health", daemon=True).start()
        threading.Thread(target=pending_entry_expiry_worker, name="pending-entry-expiry", daemon=True).start()


@app.get("/")
def index():
    return render_template_string(PAGE)


@app.get("/admin")
def admin_page():
    return render_template_string(ADMIN_PAGE)


@app.get("/api/admin/dashboard")
@require_admin
def admin_dashboard_data():
    global emergency_reset_pending
    try:
        with db_connect() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT s.id,s.seat_code,s.zone,s.status,m.full_name AS member_name FROM seats s LEFT JOIN members m ON m.id=s.member_id ORDER BY s.zone,s.seat_code")
                seats = cur.fetchall()
                cur.execute("SELECT member_no,full_name,email,active FROM members ORDER BY member_no")
                members = cur.fetchall()
                cur.execute("SELECT l.id,l.event_type,l.uid,l.outcome,l.details,l.created_at,m.full_name,m.member_no,m.email,s.seat_code FROM access_logs l LEFT JOIN members m ON m.id=l.member_id LEFT JOIN seats s ON s.id=l.seat_id ORDER BY l.created_at DESC")
                events = cur.fetchall()
        with emergency_state_lock:
            emergency = emergency_active
            reset_pending = emergency_reset_pending
            if reset_pending and time.time() - emergency_reset_requested_at > 15:
                emergency_reset_pending = False
                reset_pending = False
        return jsonify(seats=seats,members=members,events=events,
                       emergency_active=emergency,
                       emergency_reset_pending=reset_pending)
    except Exception:
        log.exception("Admin dashboard query failed")
        return jsonify(error="Could not load admin dashboard"),503


@app.post("/api/admin/emergency/reset")
@require_admin
def admin_reset_emergency():
    global emergency_reset_pending, emergency_reset_requested_at
    payload = request.get_json(silent=True) or {}
    supplied_key = str(payload.get("reset_key", ""))
    with emergency_state_lock:
        active = emergency_active
        pending = emergency_reset_pending
    if not active:
        return jsonify(ok=True, message="Emergency mode is not active.")
    if pending:
        return jsonify(error="A reset command is already awaiting Arduino confirmation."), 409
    if not ADMIN_RESET_KEY:
        return jsonify(error="ADMIN_RESET_KEY is not configured in the .env file."), 503
    if not supplied_key or not __import__("hmac").compare_digest(supplied_key, ADMIN_RESET_KEY):
        return jsonify(error="The emergency reset key is incorrect."), 403
    if not mqtt_connected.is_set():
        return jsonify(error="MQTT is offline. The emergency remains latched; no reset command was sent."), 503
    # The reset key is never published to MQTT or sent to the Arduino.
    with emergency_state_lock:
        emergency_reset_pending = True
        emergency_reset_requested_at = time.time()
    if not publish_control("RESET_EMERGENCY"):
        with emergency_state_lock:
            emergency_reset_pending = False
            emergency_reset_requested_at = 0.0
        return jsonify(error="Reset command could not be delivered. Emergency remains latched."), 503
    try:
        with db_connect() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                db_log(cur, "admin_emergency_reset_request", outcome="warning",
                       details="Admin key verified by Flask; keyless reset command sent; awaiting Arduino RESET confirmation")
                conn.commit()
    except Exception:
        log.exception("Could not write emergency reset request audit log")
    broadcast({"type": "refresh"})
    return jsonify(ok=True, pending_confirmation=True,
                   message="Reset command sent. Emergency status will change only after the Arduino confirms RESET.")


@app.get("/api/status")
def api_status():
    with db_state_lock:
        database = db_ok
    with gate_state_lock:
        gate = gate_state.copy()
    with emergency_state_lock:
        emergency = emergency_active
    return jsonify(mqtt=mqtt_connected.is_set(), database=database,
                   gate=gate, emergency_active=emergency, mqtt_error=mqtt_last_error)


@app.get("/api/dashboard")
def dashboard_data():
    global pending_entry
    try:
        with db_connect() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """SELECT s.id,s.seat_code,s.zone,s.status,s.member_id,s.assigned_uid,
                              s.provisional,s.assigned_at,m.full_name AS member_name
                       FROM seats s LEFT JOIN members m ON m.id=s.member_id
                       ORDER BY s.zone,s.seat_code"""
                )
                seats = cur.fetchall()
                cur.execute(
                    """SELECT COUNT(*) AS total,
                       COUNT(*) FILTER (WHERE status='available') AS available,
                       COUNT(*) FILTER (WHERE status IN ('occupied','reserved')) AS in_use
                       FROM seats"""
                )
                summary = cur.fetchone()
        with pending_entry_lock:
            pending = None
            if pending_entry:
                if time.time() - pending_entry["created_at"] <= PENDING_ENTRY_TTL_SECONDS:
                    pending = {"member_no": pending_entry["member_no"],
                               "full_name": pending_entry["full_name"],
                               "expires_at": pending_entry["expires_at"]}
                else:
                    pending_entry = None
        return jsonify(seats=seats, summary=summary, pending_member=pending)
    except Exception:
        log.exception("Dashboard query failed")
        return jsonify(error="Database unavailable"), 503


@app.get("/events")
def event_stream():
    q = queue.Queue(maxsize=100)
    with subscribers_lock:
        subscribers.add(q)

    @stream_with_context
    def generate():
        try:
            yield "event: connected\ndata: {}\n\n"
            while True:
                try:
                    data = q.get(timeout=20)
                    yield f"data: {data}\n\n"
                except queue.Empty:
                    yield ": keep-alive\n\n"
        finally:
            with subscribers_lock:
                subscribers.discard(q)
    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/manual-entry")
def manual_member_entry():
    """Resolve a member number to its one active registered RFID UID."""
    payload = request.get_json(silent=True) or {}
    member_no = str(payload.get("member_no", "")).strip()
    if not member_no:
        return jsonify(error="Please enter your Member ID."), 400

    with emergency_state_lock:
        if emergency_active:
            return jsonify(error="Manual entry is unavailable while emergency mode is active."), 423

    try:
        with db_connect() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """SELECT m.id, m.member_no, m.full_name, c.uid
                       FROM members m
                       JOIN cards c ON c.member_id=m.id
                       WHERE UPPER(m.member_no)=UPPER(%s)
                         AND m.active=TRUE AND c.active=TRUE
                       ORDER BY c.created_at DESC""",
                    (member_no,)
                )
                matches = cur.fetchall()

        if not matches:
            return jsonify(error="Member ID not found, inactive, or has no active registered RFID card."), 404
        if len(matches) > 1:
            return jsonify(error="More than one active RFID card is registered for this member. Please contact the library desk."), 409

        result = process_entry(matches[0]["uid"], source="MANUAL_MEMBER_ID", bypass_duplicate=True)
        if not result or not result.get("ok"):
            return jsonify(error=(result or {}).get("error", "Manual entry could not be authorised.")), 409
        return jsonify(ok=True, message=result.get("message"), pending=result.get("pending", False)), 200
    except Exception:
        log.exception("Manual member-ID entry failed for %s", member_no)
        return jsonify(error="Could not verify the Member ID. Please contact the library desk."), 500


@app.post("/api/seats/<int:seat_id>/select")
def select_seat(seat_id):
    """Assign the selected available seat to the currently verified RFID member."""
    global pending_entry
    with emergency_state_lock:
        if emergency_active:
            return jsonify(error="Seat selection is disabled while emergency mode is active."), 423
    with pending_entry_lock:
        current = dict(pending_entry) if pending_entry else None
        if not current or time.time() >= current.get("expires_at", current["created_at"] + PENDING_ENTRY_TTL_SECONDS):
            pending_entry = None
            return jsonify(error="Please scan your library card again before selecting a seat."), 409

        try:
            with db_connect() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute("SELECT id,active FROM members WHERE id=%s FOR UPDATE",
                                (current["member_id"],))
                    member = cur.fetchone()
                    if not member or not member["active"]:
                        return jsonify(error="Member is no longer active. Please contact the library desk."), 403
                    cur.execute("SELECT id,status,seat_code FROM seats WHERE id=%s FOR UPDATE",
                                (seat_id,))
                    seat = cur.fetchone()
                    if not seat:
                        return jsonify(error="Seat not found."), 404
                    if seat["status"] != "available":
                        return jsonify(error="That seat is no longer available. Please choose another."), 409
                    cur.execute("SELECT id FROM seats WHERE member_id=%s FOR UPDATE",
                                (current["member_id"],))
                    if cur.fetchone():
                        return jsonify(error="This member already has a seat assigned."), 409
                    cur.execute(
                        """UPDATE seats SET status='occupied', member_id=%s,
                           assigned_uid=%s, provisional=TRUE, assigned_at=NOW(), updated_at=NOW()
                           WHERE id=%s AND status='available'""",
                        (current["member_id"], current["uid"], seat_id)
                    )
                    if cur.rowcount != 1:
                        return jsonify(error="Seat could not be reserved. Please choose another."), 409
                    db_log(cur, "booking", current["uid"], current["member_id"], seat_id,
                           "allowed", "Member selected seat after RFID verification; awaiting IR entry passage")
                    conn.commit()

            published = publish_control(f"UNLOCK|ENTRY|{current['uid']}")
            pending_entry = None
            if published:
                set_gate("success", f"Seat {seat['seat_code']} selected. Gate opening — please enter.")
            else:
                set_gate("warning", f"Seat {seat['seat_code']} selected, but the gate command was not delivered. Please ask the library desk.")
            broadcast({"type": "refresh"})
            return jsonify(ok=True, mqtt_published=published, seat_code=seat["seat_code"])
        except Exception:
            log.exception("Member seat selection failed")
            return jsonify(error="Could not assign the selected seat."), 500


@app.post("/api/seats/<int:seat_id>/book")
@require_admin
def book_seat(seat_id):
    member_no = (request.json or {}).get("member_no", "").strip()
    if not member_no:
        return jsonify(error="member_no is required"), 400
    try:
        with db_connect() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT id,full_name,active FROM members WHERE member_no=%s FOR UPDATE",
                            (member_no,))
                member = cur.fetchone()
                if not member or not member["active"]:
                    return jsonify(error="Member not found or inactive"), 404
                cur.execute("SELECT id,status FROM seats WHERE id=%s FOR UPDATE", (seat_id,))
                seat = cur.fetchone()
                if not seat:
                    return jsonify(error="Seat not found"), 404
                cur.execute("SELECT id,seat_code FROM seats WHERE member_id=%s FOR UPDATE",
                            (member["id"],))
                existing = cur.fetchone()
                if existing:
                    return jsonify(error=f"Member already has seat {existing['seat_code']}"), 409
                if seat["status"] != "available":
                    return jsonify(error="Seat is not available"), 409
                cur.execute(
                    """UPDATE seats SET status='reserved',member_id=%s,assigned_uid=NULL,
                       provisional=FALSE,assigned_at=NOW(),updated_at=NOW() WHERE id=%s""",
                    (member["id"], seat_id)
                )
                db_log(cur, "booking", None, member["id"], seat_id, "allowed",
                       "Seat reserved through kiosk dashboard")
                conn.commit()
        broadcast({"type": "refresh"})
        return jsonify(ok=True)
    except Exception:
        log.exception("Seat booking failed")
        return jsonify(error="Could not book seat"), 500


@app.post("/api/seats/<int:seat_id>/release")
@require_admin
def release_seat(seat_id):
    try:
        with db_connect() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT id,member_id,seat_code FROM seats WHERE id=%s FOR UPDATE",
                            (seat_id,))
                seat = cur.fetchone()
                if not seat:
                    return jsonify(error="Seat not found"), 404
                if seat["member_id"]:
                    cur.execute("SELECT full_name FROM members WHERE id=%s",
                                (seat["member_id"],))
                    m = cur.fetchone()
                    name = m["full_name"] if m else "Member"
                else:
                    name = "Unassigned"
                cur.execute(
                    """UPDATE seats SET status='available',member_id=NULL,assigned_uid=NULL,
                       provisional=FALSE,assigned_at=NULL,updated_at=NOW() WHERE id=%s""",
                    (seat_id,)
                )
                db_log(cur, "seat_release", None, seat["member_id"], seat_id,
                       "allowed", "Manual release from dashboard")
                conn.commit()
        broadcast({"type": "refresh"})
        return jsonify(ok=True, released=name)
    except Exception:
        log.exception("Seat release failed")
        return jsonify(error="Could not release seat"), 500


@app.get("/health")
def health():
    with db_state_lock:
        database = db_ok
    return jsonify(ok=database, database=database, mqtt=mqtt_connected.is_set()), (
        200 if database else 503
    )


# Start one MQTT consumer and health monitor for this application process.
# Run one Gunicorn worker with this in-process SSE/MQTT architecture.
start_background_workers()

if __name__ == "__main__":
    app.run(host=os.getenv("HOST", "0.0.0.0"),
            port=int(os.getenv("PORT", "5000")),
            debug=os.getenv("DEBUG", "false").lower() == "true",
            threaded=True, use_reloader=False)
