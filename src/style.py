"""Visual styling for the app.

Kept apart from behaviour so the interface can be adjusted without touching
the pipeline. Colours are fixed rather than inherited from the system theme,
because the window is small, glanced at mid-sentence, and needs the recording
state readable at a glance.
"""

CSS = b"""
window.rovoice {
  background: #14161b;
}

/* ---------- header ---------- */

.brand {
  font-size: 15px;
  font-weight: 700;
  color: #eef1f7;
}

.brand-sub {
  font-size: 11px;
  color: #79839a;
}

/* ---------- terminal groups ---------- */

.group-head {
  font-size: 10px;
  font-weight: 700;
  color: #79839a;
  letter-spacing: 1.2px;
}

.group-count {
  font-size: 10px;
  color: #5c6478;
}

.addtab {
  min-width: 26px;
  min-height: 26px;
  padding: 0;
  border-radius: 7px;
  background: #2f8f5b;
  border: 1px solid #3fae70;
  color: #ffffff;
  font-size: 15px;
  font-weight: 700;
  text-shadow: none;
}

.addtab:hover {
  background: #3fae70;
  border-color: #55c98a;
}

.addtab:active {
  background: #26744a;
}

/* ---------- scrollbar ---------- */

scrollbar {
  background: transparent;
  border: none;
}

scrollbar slider {
  background: #333b4a;
  border: none;
  border-radius: 4px;
  min-width: 7px;
  margin: 2px;
}

scrollbar slider:hover   { background: #465166; }
scrollbar slider:active  { background: #5a6880; }
scrollbar trough         { background: transparent; border: none; }

/* ---------- session rows ---------- */

list.sessions {
  background: transparent;
}

list.sessions > row {
  background: #1a1e26;
  border: 1px solid #232833;
  border-radius: 10px;
  margin: 3px 4px 3px 0px;
  padding: 9px 11px;
}

list.sessions > row:hover {
  background: #1f242e;
  border-color: #2f3644;
}

list.sessions > row:selected {
  background: #223026;
  border-color: #3f7d5c;
}

list.sessions > row.heading,
list.sessions > row.heading:hover {
  background: transparent;
  border: none;
  /* right padding keeps the + button clear of the scrollbar column */
  padding: 12px 6px 2px 2px;
  margin: 0px;
}

.session-name {
  font-size: 13px;
  font-weight: 600;
  color: #dfe4ee;
}

row:selected .session-name {
  color: #a6e9c1;
}

.session-meta {
  font-size: 11px;
  color: #79839a;
}

.badge-busy   { color: #e8b84b; font-size: 10px; font-weight: 700; }
.badge-idle   { color: #6f7a90; font-size: 10px; font-weight: 700; }
.badge-shell  { color: #6ba8e8; font-size: 10px; font-weight: 700; }
.badge-wait   { color: #d98452; font-size: 10px; font-weight: 700; }

/* ---------- footer ---------- */

.footer {
  background: #1a1e26;
  border-top: 1px solid #232833;
}

levelbar.mic block.filled {
  background: #4fbe86;
  border-radius: 2px;
  min-height: 5px;
}

levelbar.mic block.empty {
  background: #232833;
  border-radius: 2px;
  min-height: 5px;
}

levelbar.mic.hot block.filled {
  background: #e0603f;
}

.hint {
  font-size: 12px;
  color: #9aa4ba;
}

.hint-key {
  font-size: 12px;
  font-weight: 700;
  color: #eef1f7;
}

.recording {
  font-size: 12px;
  font-weight: 700;
  color: #ff7a5c;
}

.problem {
  font-size: 12px;
  color: #e0603f;
}

.result {
  font-size: 11px;
  color: #8d97ad;
}

/* ---------- output language toggle ---------- */

.langtoggle {
  border: 1px solid #2e3440;
  border-radius: 7px;
  background: #1a1e26;
  padding: 2px;
}

button.langbtn {
  min-height: 20px;
  min-width: 30px;
  padding: 1px 8px;
  margin: 0px 1px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: #79839a;
  font-size: 11px;
  font-weight: 700;
  text-shadow: none;
  box-shadow: none;
}

button.langbtn:hover {
  background: #232833;
  color: #c4ccdb;
}

button.langbtn:checked {
  background: #2f8f5b;
  color: #ffffff;
}

button.syncbtn {
  min-width: 26px;
  min-height: 26px;
  padding: 0px;
  margin-left: 6px;
  border: none;
  border-radius: 7px;
  background: transparent;
  color: #79839a;
  box-shadow: none;
}

button.syncbtn:hover {
  background: #232833;
  color: #eef1f7;
}

/* ---------- conversation picker ---------- */

.dimmed {
  color: #5c6478;
}

entry.convsearch {
  background: #1a1e26;
  color: #dfe4ee;
  border: 1px solid #2e3440;
  border-radius: 8px;
  padding: 6px 8px;
  caret-color: #dfe4ee;
}

entry.convsearch:focus {
  border-color: #3f7d5c;
  /* the stock theme paints an accent-coloured focus ring that clashes */
  box-shadow: none;
  outline: none;
}

.group-path {
  font-size: 10px;
  color: #4e5666;
}

paned > separator {
  background: #232833;
  min-height: 1px;
  margin: 6px 0px;
}

.chosen {
  color: #6fdca0;
}

/* ---------- close session ---------- */

button.closebtn {
  min-width: 22px;
  min-height: 22px;
  padding: 0px;
  margin: 0px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: #e05252;
  font-size: 15px;
  font-weight: 700;
  text-shadow: none;
  box-shadow: none;
}

button.closebtn:hover {
  background: #e05252;
  color: #ffffff;
}

button.closebtn:active {
  background: #b53c3c;
}
"""
