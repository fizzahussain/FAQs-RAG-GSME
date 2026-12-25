"use strict";
const $ = id => document.getElementById(id);
function addSectionClose(section){
 if(!(section instanceof HTMLDetailsElement)||!section.open||section.querySelector(":scope > .section-close"))return;
 const close=document.createElement("button");close.type="button";close.className="section-close";close.textContent="Close section";
 close.onclick=()=>{section.open=false;section.querySelector("summary").focus({preventScroll:true});};section.append(close);
}
document.addEventListener("toggle",event=>addSectionClose(event.target),true);
document.querySelectorAll("details[open]").forEach(addSectionClose);
document.addEventListener("keydown",event=>{
 const section=document.activeElement?.closest("details[open]");
 if(event.key==="Escape"&&section){section.open=false;section.querySelector("summary").focus({preventScroll:true});}
});
const sectionNavigation=document.querySelector(".tabs");
const collapseSections=document.createElement("button");collapseSections.type="button";collapseSections.className="section-close";collapseSections.textContent="Collapse sections";
collapseSections.onclick=()=>document.querySelectorAll("details[open]").forEach(section=>section.open=false);
sectionNavigation.append(collapseSections);
sectionNavigation.addEventListener("click",event=>{
 const link=event.target.closest("a");if(!link)return;
 sectionNavigation.querySelectorAll("a").forEach(item=>item.setAttribute("aria-current",String(item===link)));
});
function card(title, detail) { const d=document.createElement("div"), t=document.createElement("strong"), p=document.createElement("p"); d.className="card";t.textContent=title;p.textContent=detail;d.append(t,p);return d; }
async function api(path, options={}) {
 const headers=new Headers(options.headers || {}); if (options.method && options.method!=="GET") headers.set("X-GSME-Session","1");
 const r=await fetch("/api/"+path,{...options,headers,credentials:"same-origin"});
 if(!r.ok){let b;try{b=await r.json();}catch{} if(r.status===401||(r.status===403&&path==="access/me")){$("admin-content").hidden=true;$("admin-gate").hidden=false;}
  const detail=typeof b?.detail==="string"?b.detail:"Unable to complete this action. Please try again.";
  const error=new Error(r.status>=500?"This service is temporarily unavailable. Please try again shortly.":detail);
  error.requestId=r.headers.get("X-GSME-Request-ID");error.status=r.status;throw error;}return r;
}
async function companyJson(path,body,method="POST"){return (await api(path,{method,headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})).json();}
function bookingState(state){return ({pending_approval:"Awaiting staff approval",creating:"Checking Calendar confirmation",confirmed:"Confirmed",denied:"Denied"})[state]||state;}
function adminNotice(message, error=false){
 const node=$("admin-notice"), problem=typeof message==="object"?message:null;
 node.replaceChildren(document.createTextNode(problem?.message||message));node.classList.toggle("error",error||Boolean(problem));
 if(problem?.requestId){const detail=document.createElement("details"),summary=document.createElement("summary");summary.textContent="Technical details for support";detail.append(summary,document.createTextNode(`Request ${problem.requestId} · HTTP ${problem.status}`));node.append(detail);}
}
function contactLine(row){
  const p=document.createElement("p");p.className="booking-contact";
  p.textContent=row.requester_name ? `Contact: ${row.requester_name}${row.guest_contact ? " (provided by guest; unverified)" : ""}. ` : "No contact name supplied. ";
  if(row.requester_email){const a=document.createElement("a");a.href="mailto:"+encodeURIComponent(row.requester_email);a.textContent=row.requester_email;p.append(a);}
  else p.append("No contact email supplied for this meeting.");
  return p;
}
async function loadAdmin(){
 const me=await (await api("access/me")).json();
 if(me.role!=="admin"){$("admin-content").hidden=true;$("admin-gate").hidden=false;throw new Error("Your account does not have administrator access.");}
 $("admin-gate").hidden=true;$("admin-content").hidden=false;
 $("operations-account").textContent=(me.email||me.display_name||(me.subject ? "Account …"+me.subject.slice(-8) : "Signed-in account"))+" · Admin";
 $("operations-signout").hidden=false;
 const adminOption=$("role-value").querySelector('option[value="admin"]');
 adminOption.disabled=!me.can_grant_admin;
 $("member-list").textContent=me.can_grant_admin
   ? "You are the designated workspace administrator. You can grant Admin access to another account."
   : "You are an administrator. Only the designated workspace administrator can grant Admin access.";
 const resources=await (await api("calendar/resources")).json();
 $("calendar-connection").textContent = !resources.enabled ? "Google Calendar credentials still need to be configured on the server." : resources.resources.length ? "Calendar connection configured. Availability is checked with Google when a visitor requests a time." : "One more step: add your booking calendar below so visitors can request a meeting.";
 $("booking-email-status").textContent = resources.notifications_enabled ? "Booking email sender configured. Check delivery in Database records → Booking emails." : "Booking emails are not configured yet. Meeting changes still appear in the requester's app; add the separate Muse SMTP settings to send emails.";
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
      row.className = "card"; row.append(text,contactLine(b));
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
            adminNotice(result.state === "confirmed" ? "Approved and confirmed in Google Calendar." : "Request denied. No Calendar event was created.",result.state!=="confirmed");
          } catch (error) { adminNotice(error,true); button.disabled = false; }
        };
        row.append(button);
      }
      $("booking-reviews").append(row);
    }
    if (!reviews.bookings.length) $("booking-reviews").textContent = "No requests awaiting your review.";
    const managed = await (await api("bookings/manage")).json();
    $("booking-managed").replaceChildren();
    for(const b of managed.bookings){
      const row=document.createElement("div"), summary=document.createElement("strong");row.className="card";
      summary.textContent=`${b.title} · ${new Date(b.starts_at).toLocaleString()} – ${new Date(b.ends_at).toLocaleString()} · ${b.state}`;
      row.append(summary,contactLine(b));
      if(b.request_note){const p=document.createElement("p");p.textContent="Requester note: "+b.request_note;row.append(p);}
      if(b.state==="confirmed"||b.state==="rescheduling"){
        const form=document.createElement("form"), start=document.createElement("input"), end=document.createElement("input"), change=document.createElement("button");
        start.type=end.type="datetime-local";start.required=end.required=true;
        const local=value=>{const d=new Date(value);return new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,16);};
        start.value=local(b.reschedule_starts_at||b.starts_at);end.value=local(b.reschedule_ends_at||b.ends_at);change.type="submit";change.textContent=b.state==="rescheduling"?"Retry time change":"Reschedule";
        if(b.state==="rescheduling"){start.disabled=end.disabled=true;}
        form.className="booking-reschedule";form.append(start,end,change);
        form.onsubmit=async event=>{event.preventDefault();const from=new Date(start.value),to=new Date(end.value);
          if(!Number.isFinite(from.getTime())||!Number.isFinite(to.getTime())||to<=from){adminNotice("Choose a valid start and end time.",true);return;}
          if(!window.confirm(`Move ${b.title} to ${from.toLocaleString()} – ${to.toLocaleString()}?`))return;
          change.disabled=true;try{await companyJson(`bookings/${b.id}/reschedule`,{starts_at:from.toISOString(),ends_at:to.toISOString(),confirmed:true});await loadAdmin();adminNotice("Meeting time changed in Google Calendar. The requester can see the new time in Meetings.");}
          catch(error){adminNotice(error,true);change.disabled=false;}};
        row.append(form);
        if(b.state==="rescheduling"){
          const abort=document.createElement("button");abort.type="button";abort.className="secondary-button";abort.textContent="Keep original time";
          abort.onclick=async()=>{if(!window.confirm("Keep the original time? This is allowed only if Google Calendar still has the original event."))return;
            abort.disabled=true;try{await companyJson(`bookings/${b.id}/reschedule/abort`,{confirmed:true});await loadAdmin();adminNotice("Time change stopped. The original meeting time remains confirmed.");}
            catch(error){adminNotice(error,true);abort.disabled=false;}};
          row.append(abort);
        }
      }
      const cancel=document.createElement("button");cancel.type="button";cancel.className="danger-button";cancel.textContent=b.state==="cancelling"?"Retry cancellation":"Cancel meeting";
      cancel.disabled=b.state==="rescheduling";
      cancel.onclick=async()=>{if(!window.confirm(`Cancel ${b.title}? This removes the Google Calendar event.`))return;
        cancel.disabled=true;try{await companyJson(`bookings/${b.id}/admin-cancel`,{confirmed:true});await loadAdmin();adminNotice("Meeting cancelled in Google Calendar. The requester can see the cancellation in Meetings.",true);}
        catch(error){adminNotice(error,true);cancel.disabled=false;}};
      row.append(cancel);$("booking-managed").append(row);
    }
    if(!managed.bookings.length)$("booking-managed").textContent="No confirmed meetings yet.";
    const members = await (await api("access/members")).json();

    $("member-cards").replaceChildren(...members.members.map(m => card(m.role, m.subject)));
    const source = await (await api("integrations/muse/schedules")).json();

    $("muse-source-status").textContent = source.enabled ? source.sources.map(s =>
      `${s.schedule_kind}: checked ${s.checked_at ? new Date(s.checked_at).toLocaleString() : "not yet"}; ${s.trusted_rows} valid rows, ${s.quarantined_rows} held${s.last_error ? "; refresh failed: "+s.last_error : ""}`).join(". ") || "Waiting for initial import." : "Automatic website schedules are disabled in server settings.";
  }
 const health=await (await fetch("/health/ready",{credentials:"same-origin"})).json();
 $("service-status").replaceChildren(...Object.entries(health.checks||{}).map(([k,v])=>card(({postgres:"Booking & document database",qdrant:"Document search index",files:"Persistent file storage"})[k]||k,v?"Connected":"Needs attention")),card("Supabase account recheck",me.supabase_recheck_configured?"Configured: active sessions are rechecked every five minutes.":"Not configured: sign-in is verified by Supabase; existing sessions use the app database."));
}
async function refresh(){try{await loadAdmin();adminNotice("Workspace up to date.");}catch(e){adminNotice(e,true);}}
$("reload-admin").onclick=refresh;
$("operations-signout").onclick=async event=>{
 const button=event.currentTarget;button.disabled=true;
 try{await companyJson("auth/logout",{});location.replace("/?signin=1");}
 catch(error){adminNotice(error,true);button.disabled=false;}
};
$("check-calendar-setup").onclick=async event=>{
 const button=event.currentTarget;button.disabled=true;
 try{
  const status=await (await api("calendar/setup-status")).json();
  $("calendar-setup-status").textContent=`Workspace ${status.workspace}: ${status.active} active calendars out of ${status.registered} registered. Google credentials ${status.credentials_configured ? "configured" : "missing"}. ${status.message}`;
 }catch(error){adminNotice(error,true);}finally{button.disabled=false;}
};
$("resource-form").onsubmit=async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;try{await companyJson("calendar/resources",{name:$("resource-name").value.trim(),calendar_id:$("resource-calendar").value.trim(),timezone:$("resource-timezone").value.trim()});await loadAdmin();adminNotice("Calendar saved. Visitors can now request meetings from the chat.");}catch(e){adminNotice(e,true);}finally{b.disabled=false;}};
$("role-form").onsubmit=async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;try{let subject=$("role-subject").value.trim();if(!subject.includes(":"))subject="supabase:"+subject;await companyJson("access/members",{subject,role:$("role-value").value},"PUT");await loadAdmin();adminNotice("Team access updated.");}catch(e){adminNotice(e,true);}finally{b.disabled=false;}};
$("admin-password-recover-form").onsubmit=async e=>{e.preventDefault();const b=e.submitter,n=$("admin-password-recover-notice");b.disabled=true;n.classList.remove("error");n.textContent="";try{const result=await companyJson("admin/accounts/password/recover",{email:$("admin-recover-email").value.trim()});n.textContent=result.message;e.currentTarget.reset();}catch(error){n.textContent=error.message;n.classList.add("error");}finally{b.disabled=false;}};
$("refresh-muse-source").onclick=async e=>{const b=e.target;b.disabled=true;try{await companyJson("integrations/muse/schedules/refresh",{confirmed:true});await loadAdmin();adminNotice("Schedule refresh complete.");}catch(e){adminNotice(e,true);}finally{b.disabled=false;}};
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
