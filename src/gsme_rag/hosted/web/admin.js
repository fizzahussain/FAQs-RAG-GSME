"use strict";
const $ = id => document.getElementById(id);
function card(title, detail) { const d=document.createElement("div"), t=document.createElement("strong"), p=document.createElement("p"); d.className="card";t.textContent=title;p.textContent=detail;d.append(t,p);return d; }
async function api(path, options={}) {
 const headers=new Headers(options.headers || {}); if (options.method && options.method!=="GET") headers.set("X-GSME-Session","1");
 const r=await fetch("/api/"+path,{...options,headers,credentials:"same-origin"});
 if(!r.ok){let b;try{b=await r.json();}catch{} if([401,403].includes(r.status)){$("admin-content").hidden=true;$("admin-gate").hidden=false;}throw new Error(typeof b?.detail==="string"?b.detail:"Unable to complete this action. Please try again.");}return r;
}
async function companyJson(path,body,method="POST"){return (await api(path,{method,headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})).json();}
function bookingState(state){return ({pending_approval:"Awaiting staff approval",creating:"Checking Calendar confirmation",confirmed:"Confirmed",denied:"Denied"})[state]||state;}
async function loadAdmin(){
 const me=await (await api("access/me")).json();
 if(me.role!=="admin"){$("admin-content").hidden=true;$("admin-gate").hidden=false;throw new Error("Your account does not have administrator access.");}
 $("admin-gate").hidden=true;$("admin-content").hidden=false;
 const adminOption=$("role-value").querySelector('option[value="admin"]');
 adminOption.disabled=!me.can_grant_admin;
 $("member-list").textContent=me.can_grant_admin
   ? "You are the designated workspace administrator. You can grant Admin access to another account."
   : "You are an administrator. Only the designated workspace administrator can grant Admin access.";
 const resources=await (await api("calendar/resources")).json();
 $("calendar-connection").textContent = !resources.enabled ? "Google Calendar credentials still need to be configured on the server." : resources.resources.length ? "Calendar connection configured. Availability is checked with Google when a visitor requests a time." : "One more step: add your booking calendar below so visitors can request a meeting.";
 $("calendar-setup").open = !resources.resources.length;
 $("calendar-list").replaceChildren(...resources.resources.map(r=>card(r.name,r.timezone)));
 const selected = $("admin-calendar-resource").value;
 $("admin-calendar-resource").replaceChildren(...resources.resources.map(r=>new Option(r.name,r.id)));
 if(resources.resources.some(r=>r.id===selected))$("admin-calendar-resource").value=selected;
 if(!$("admin-calendar-date").value){const d=new Date();$("admin-calendar-date").value=new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,10);}
 if(resources.resources.length) await loadCalendar();

  if (me.role === "admin") {
    const reviews = await (await api("bookings/review")).json();

    $("booking-reviews").replaceChildren();
    $("request-count").textContent = `${reviews.bookings.length} awaiting review`;
    for (const b of reviews.bookings) {
      const row = document.createElement("div"), text = document.createElement("p");
      const resourceName = resources.resources.find(r => r.id === b.resource_id)?.name || "Calendar";
      text.textContent = `${resourceName}: ${b.title}, ${new Date(b.starts_at).toLocaleString()} to ${new Date(b.ends_at).toLocaleString()} (${bookingState(b.state)})`;
      if (b.guest_contact) text.textContent += ` Contact supplied by guest (unverified): ${b.requester_name || ""}, ${b.requester_email || ""}.`;
      row.className = "card"; row.append(text);
      if (b.request_note) { const note=document.createElement("p"); note.textContent="Requester note: "+b.request_note; row.append(note); }
      if (b.shared_context) { const context=document.createElement("pre"); context.textContent="Context shared by requester:\n"+b.shared_context; row.append(context); }
      for (const action of b.state === "creating" ? ["approve"] : ["approve", "deny"]) {
        const button = document.createElement("button"); button.type = "button";
        button.textContent = action === "deny" ? "Deny" : b.state === "creating" ? "Check / finish approved booking" : "Approve";
        button.onclick = async () => {
          if (!window.confirm(`${action === "deny" ? "Deny" : "Approve"} this meeting request?`)) return;
          button.disabled = true;
          try {
            const result = await companyJson(`bookings/${b.id}/${action}`, {confirmed:true});
            await loadAdmin();
            $("admin-notice").textContent = result.state === "confirmed" ? "Approved and confirmed in Google Calendar." : "Request denied. No Calendar event was created.";
          } catch (error) { $("admin-notice").textContent = error.message; button.disabled = false; }
        };
        row.append(button);
      }
      $("booking-reviews").append(row);
    }
    if (!reviews.bookings.length) $("booking-reviews").textContent = "No requests awaiting your review.";
    const members = await (await api("access/members")).json();

    $("member-cards").replaceChildren(...members.members.map(m => card(m.role, m.subject)));
    const source = await (await api("integrations/muse/schedules")).json();

    $("muse-source-status").textContent = source.enabled ? source.sources.map(s =>
      `${s.schedule_kind}: checked ${s.checked_at ? new Date(s.checked_at).toLocaleString() : "not yet"}; ${s.trusted_rows} valid rows, ${s.quarantined_rows} held${s.last_error ? "; refresh failed: "+s.last_error : ""}`).join(". ") || "Waiting for initial import." : "Automatic website schedules are disabled in server settings.";
  }
 const health=await (await fetch("/health/ready",{credentials:"same-origin"})).json();
 $("service-status").replaceChildren(...Object.entries(health.checks||{}).map(([k,v])=>card(({postgres:"Booking & document database",qdrant:"Document search index",files:"Persistent file storage"})[k]||k,v?"Connected":"Needs attention")),card("Supabase account recheck",me.supabase_recheck_configured?"Configured: active sessions are rechecked every five minutes.":"Not configured: sign-in is verified by Supabase; existing sessions use the app database."));
}
async function refresh(){try{await loadAdmin();$("admin-notice").classList.remove("error");$("admin-notice").textContent="Workspace up to date.";}catch(e){$("admin-notice").classList.add("error");$("admin-notice").textContent=e.message;}}
$("reload-admin").onclick=refresh;
$("resource-form").onsubmit=async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;try{await companyJson("calendar/resources",{name:$("resource-name").value.trim(),calendar_id:$("resource-calendar").value.trim(),timezone:$("resource-timezone").value.trim()});await loadAdmin();$("admin-notice").textContent="Calendar saved. Visitors can now request meetings from the chat.";}catch(e){$("admin-notice").textContent=e.message;}finally{b.disabled=false;}};
$("role-form").onsubmit=async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;try{let subject=$("role-subject").value.trim();if(!subject.includes(":"))subject="supabase:"+subject;await companyJson("access/members",{subject,role:$("role-value").value},"PUT");await loadAdmin();$("admin-notice").textContent="Team access updated.";}catch(e){$("admin-notice").textContent=e.message;}finally{b.disabled=false;}};
$("refresh-muse-source").onclick=async e=>{const b=e.target;b.disabled=true;try{await companyJson("integrations/muse/schedules/refresh",{confirmed:true});await loadAdmin();$("admin-notice").textContent="Schedule refresh complete.";}catch(e){$("admin-notice").textContent=e.message;}finally{b.disabled=false;}};
async function loadRecords(){
 const dataset=$("records-dataset").value, button=$("load-records");button.disabled=true;
 $("records-notice").textContent="Loading records...";
 try{
   const data=await (await api(`admin/records?dataset=${encodeURIComponent(dataset)}&limit=50`)).json();
   const rows=data.rows||[], target=$("records-results");target.replaceChildren();
   if(!rows.length){$("records-notice").textContent="No records found in this company workspace.";return;}
   const columns=Object.keys(rows[0]), table=document.createElement("table"), head=document.createElement("thead"), body=document.createElement("tbody"), headerRow=document.createElement("tr");
   for(const column of columns){const cell=document.createElement("th");cell.scope="col";cell.textContent=column.replaceAll("_"," ");headerRow.append(cell);}
   head.append(headerRow);
   for(const row of rows){const line=document.createElement("tr");for(const column of columns){const cell=document.createElement("td");const value=row[column];cell.textContent=value===null||value===undefined?"—":String(value);line.append(cell);}body.append(line);}
   table.append(head,body);target.append(table);$("records-notice").textContent=`Showing ${rows.length} most recent ${dataset} records.`;
 }catch(error){$("records-notice").textContent=error.message;}finally{button.disabled=false;}
}
$("load-records").onclick=loadRecords;
$("records-dataset").onchange=loadRecords;
refresh();

async function loadCalendar(){
 const resource=$("admin-calendar-resource").value;if(!resource){$("calendar-view-notice").textContent="Save a calendar to see its events.";return;}
 const start=new Date($("admin-calendar-date").value+"T00:00:00"),end=new Date(start);end.setDate(end.getDate()+7);
 $("calendar-view-notice").textContent="Loading Google Calendar...";
 try{const result=await companyJson(`calendar/resources/${resource}/events`,{starts_at:start.toISOString(),ends_at:end.toISOString()});
   const days=[];
   for(let i=0;i<7;i++){const date=new Date(start);date.setDate(date.getDate()+i);const d=card(date.toLocaleDateString(undefined,{weekday:"short",month:"short",day:"numeric"}),"");d.classList.add("calendar-day");days.push({date,node:d});}
   const parse=value=>value?.length===10?new Date(value+"T00:00:00"):new Date(value);
   for(const event of result.events){const from=parse(event.starts_at),to=parse(event.ends_at);for(const day of days){const next=new Date(day.date);next.setDate(next.getDate()+1);if(from<next&&to>day.date){const e=card(event.title,event.starts_at.length===10?"All day":from.toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"})+" - "+to.toLocaleTimeString([],{hour:"2-digit",minute:"2-digit"}));e.classList.add("calendar-event");day.node.append(e);}}}
   $("calendar-week").replaceChildren(...days.map(d=>d.node));$("calendar-view-notice").textContent=`Google Calendar events shown in your browser timezone (${Intl.DateTimeFormat().resolvedOptions().timeZone}). Calendar timezone: ${result.timezone}.`;
 }catch(e){$("calendar-view-notice").textContent=e.message;}
}
$("load-calendar").onclick=loadCalendar;
if(new URLSearchParams(location.search).get("embedded")==="1") {
 document.body.classList.add("embedded-admin");
 const section=new URLSearchParams(location.search).get("section");
 if(["requests","calendar","team","records","services"].includes(section)) document.querySelectorAll("main section").forEach(s=>s.hidden=s.id!==section);
 document.querySelector("#admin-gate a").target="_top";
}
