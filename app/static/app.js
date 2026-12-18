const healthEl = document.querySelector("#health");
const form = document.querySelector("#projectForm");
const resultEl = document.querySelector("#result");
const submit = document.querySelector("#submit");
const projectsEl = document.querySelector("#projects");

async function checkHealth(){
  try{
    const r=await fetch("/api/health"); const d=await r.json();
    const tools = d.ffmpeg_available && d.ffprobe_available ? "FFmpeg + FFprobe detected · media inspection ready" : "FFmpeg tools not fully detected · install FFmpeg to inspect videos";
    healthEl.textContent = `Local app online · ${tools}`;
  }catch{healthEl.textContent="Cannot reach local backend";}
}
function escapeHtml(s){return String(s ?? "").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
function prettySize(bytes){if(!bytes)return "Unknown size";const units=["B","KB","MB","GB"];let n=bytes,i=0;while(n>=1024&&i<units.length-1){n/=1024;i++;}return `${n.toFixed(i?1:0)} ${units[i]}`;}
function renderAnalysis(p){
  const a=p.analysis;if(!a)return "";
  const s=a.reference_style||{};const t=a.transcription||{};
  const cuts=(s.cut_timestamps_seconds||[]).slice(0,24).map(x=>`${Number(x).toFixed(1)}s`).join(", ");
  const segments=t.segments||[];
  const clipRows=(t.clips||[]).map(c=>{
    const quality=c.average_log_probability!==undefined?`Avg log-prob: ${c.average_log_probability} · Low-confidence segments: ${c.low_confidence_segments??0}`:"";
    const details=[c.language?`Language: ${c.language}${c.language_probability? ` (${Math.round(c.language_probability*100)}%)`: ""}`:"",`Segments: ${c.segments??0}`,quality,c.error||c.message||""].filter(Boolean).join(" · ");
    return `<li><b>${escapeHtml(c.file_name||`Clip ${c.clip_index}`)}</b> — ${escapeHtml(c.status||"unknown")}<small>${escapeHtml(details)}</small></li>`;
  }).join("");
  const summary=t.message||`${segments.length} timestamped speech segments · ${t.model||""} model · ${t.device||""}`;
  const editor=segments.length?`<details class="transcript-editor"><summary>Review and correct transcript (${segments.length} timestamped segments)</summary><p class="hint">Edit the Roman-script Tanglish below. Each correction is saved locally; original audio and timestamps remain unchanged. Uncertain words should be checked against the recording.</p><div class="transcript-segments">${segments.map((seg,i)=>{const flagged=Number(seg.avg_logprob??0)<-1||Number(seg.no_speech_prob??0)>0.6||Number(seg.compression_ratio??0)>2.4;return `<label class="segment-row"><span>Segment ${i+1} · ${Number(seg.start_seconds||0).toFixed(2)}–${Number(seg.end_seconds||0).toFixed(2)}s · ${escapeHtml(seg.clip_name||"Presenter clip")} · ${flagged?"Needs review":"No confidence flag"}</span>${seg.original_text&&seg.original_text!==seg.text?`<small class="original-transcript">Whisper original: ${escapeHtml(seg.original_text)}</small>`:""}<textarea class="transcript-edit" data-segment-index="${i}" rows="2">${escapeHtml(seg.text||"")}</textarea></label>`;}).join("")}</div><button class="save-transcript-btn" data-project="${escapeHtml(p.project_id)}">Save transcript corrections</button><span class="save-status" aria-live="polite"></span></details>`:"";
  return `<div class="analysis"><strong>Reference style analysis</strong><p>${escapeHtml(s.orientation||"?")} · ${escapeHtml(s.resolution||"?")} · ${escapeHtml(s.detected_cut_count??0)} detected cuts · average shot ${escapeHtml(s.average_shot_seconds??"?")}s · median ${escapeHtml(s.median_shot_seconds??"?")}s</p><small>Detected cut timestamps: ${escapeHtml(cuts||"No clear cuts detected")}</small><p class="hint">${escapeHtml(s.measurement_note||"")}</p><strong>Speech transcription · Tanglish (Roman script)</strong><p class="hint">Tamil words are written using English letters, not translated. English technical terms are retained.</p><p>${escapeHtml(summary)}</p>${clipRows?`<details><summary>Per-clip transcription diagnostics</summary><ul>${clipRows}</ul></details>`:""}${editor}${segments.length?`<details><summary>Show transcript (plain text)</summary><pre>${escapeHtml(t.transcript_text||segments.map(x=>x.text).join("\\n"))}</pre></details>`:""}</div>`;
}

function renderAnimationMatchResults(p){
  const review=p.analysis?.animation_review;
  if(!review||!review.matches)return "";
  const rows=review.matches.map(function(match){
    const candidates=match.candidates||[];
    return '<div class="animation-match"><b>'+escapeHtml(match.file_name)+'</b>'+(candidates.length?candidates.map(function(candidate){
      return '<p><strong>'+candidate.score+'% word overlap</strong> · '+Number(candidate.start_seconds||0).toFixed(2)+'–'+Number(candidate.end_seconds||0).toFixed(2)+'s<br>'+escapeHtml(candidate.text)+'<small>Shared words: '+escapeHtml(candidate.matched_terms.join(", "))+'</small></p>';
    }).join(''):'<p>No shared words found. Review this clip manually.</p>')+'</div>';
  }).join('');
  return '<div class="animation-match-list">'+rows+'</div><p class="hint">'+escapeHtml(review.method_note||"")+'</p>';
}




function renderOrderList(role,files,savedOrder){
 const order=savedOrder?.[role]||files.map((_,i)=>i+1);
 const rows=order.map((originalIndex,pos)=>{
  const file=files[originalIndex-1]||{}, name=file.original_name||file.stored_name||("Clip "+originalIndex);
  return '<div class="order-row" data-original-index="'+originalIndex+'"><span class="order-number">'+(pos+1)+'</span><span class="order-name">'+escapeHtml(name)+'</span><span class="order-actions"><button type="button" class="move-clip-btn" data-direction="-1" '+(pos===0?'disabled':'')+'>↑</button><button type="button" class="move-clip-btn" data-direction="1" '+(pos===order.length-1?'disabled':'')+'>↓</button></span></div>';
 }).join("");
 return '<div class="order-group"><strong>'+(role==="presenter"?"Jesica / presenter order":"Animation order")+'</strong><div class="clip-order-list" data-role="'+role+'">'+rows+'</div></div>';
}
function renderClipOrder(p){
 const files=p.files||{};
 return '<div class="clip-order-editor"><h4>Arrange clip order before drafting</h4><p class="hint">Move clips up or down. Pairing follows the new positions: presenter position 1 pairs with animation position 1. Source files are not changed.</p>'+renderOrderList("presenter",files.presenter||[],p.clip_order)+renderOrderList("animation",files.animation||[],p.clip_order)+'<button class="save-order-btn" data-project="'+escapeHtml(p.project_id)+'">Save clip order</button><span class="order-save-status" aria-live="polite"></span></div>';
}
function renderScriptWorkspace(p){
 const pairs=p.script_pairings||[];
 const rows=pairs.map(pair=>'<div class="script-pair"><b>Order '+pair.order+'</b><span>'+escapeHtml(pair.presenter||"No presenter clip")+'</span><span>↔</span><span>'+escapeHtml(pair.animation||"No animation clip")+'</span></div>').join("");
 const plan=p.edit_plan;
 const planButton=p.script_saved&&p.analysis?.transcription?.segments?.length?'<button class="build-plan-btn" data-project="'+escapeHtml(p.project_id)+'">'+(plan?'Rebuild AI edit plan':'Create automatic edit plan')+'</button>':"";
 return '<section class="script-workspace"><h3>Script-led editing brief</h3><p class="hint">Paste the exact spoken script and place [animation 1], [animation 2], etc. immediately after the sentence where each animation should begin. The marker number selects the matching numbered animation filename (for example, [animation 2] selects Animation Video 2); if filenames are not numbered, it uses the confirmed animation order.</p><textarea class="project-script" rows="8" maxlength="20000" placeholder="Paste the full spoken script. Add [animation 1] after the sentence where Animation Video 1 should start, [animation 2] where Animation Video 2 should start, and so on.">'+escapeHtml(p.script||"")+'</textarea><button class="save-script-btn" data-project="'+escapeHtml(p.project_id)+'">Save script and confirm clip order</button><span class="script-save-status" aria-live="polite"></span>'+(p.script_saved?renderClipOrder(p)+'<div class="script-pairings"><strong>Confirmed clip pairing</strong>'+rows+'</div>':"")+planButton+(plan?renderEditPlan(p):"")+'</section>';
}
function renderEditPlan(p){
 const plan=p.edit_plan||{}, items=plan.items||[];
 const rows=items.map((item,i)=>{
  const choice=item.visual_mode==="animation_full"?"Full-screen paired animation":"Jesica / presenter";
  const anim=item.animation_file?'<small class="hint">Paired animation: '+escapeHtml(item.animation_file)+(item.visual_mode==="animation_full"?' · animation source '+Number(item.animation_seek_seconds||0).toFixed(2)+'s':'')+'</small>':"";
  return '<div class="timeline-row"><div class="timeline-row-head"><b>Scene '+(i+1)+' · '+choice+'</b><span>'+Number(item.source_in||0).toFixed(2)+'–'+Number(item.source_out||0).toFixed(2)+'s · '+escapeHtml(item.presenter_file||"presenter clip")+'</span></div><p class="timeline-caption">'+escapeHtml(item.speech_text||"")+'</p><small class="hint">AI decision: '+escapeHtml(item.decision_reason||"Keep the clearest visual for this part.")+'</small>'+anim+(item.callout?'<p class="timeline-callout-preview">'+escapeHtml(item.callout)+'</p>':"")+'</div>';
 }).join("");
 const alignments=(plan.animation_alignment||[]).map(row=>{
  const detail=row.status==="matched"?' · starts at '+Number(row.start_seconds||0).toFixed(2)+'s in presenter clip '+escapeHtml(row.clip_index)+' · script phrase: '+escapeHtml(row.anchor_text||""):'';
  return '<li><b>'+escapeHtml(row.animation_file||("Animation "+(row.animation_number||"")) )+'</b> · '+escapeHtml(row.status||"unknown")+detail+' — '+escapeHtml(row.message||"")+'</li>';
 }).join("");
 return '<div class="edit-plan"><div class="edit-plan-head"><strong>Automatic editing decisions · '+items.length+' speech segments</strong><p class="hint">'+escapeHtml(plan.method_note||"")+'</p><p class="hint">'+(plan.animation_scene_count||0)+' animation-led scenes · '+(plan.presenter_scene_count||0)+' presenter-led scenes selected automatically.</p>'+(alignments?'<details><summary>Voice-over alignment report</summary><ul>'+alignments+'</ul></details>':"")+'</div>'+rows+(p.rendered_file?'<p><a class="render-link" href="/api/projects/'+escapeHtml(p.project_id)+'/rendered" target="_blank">Preview / download rendered Reel</a></p>':"")+'<button class="render-reel-btn" data-project="'+escapeHtml(p.project_id)+'">'+(p.render_status==="complete"?"Render again":"Render final Reel")+'</button><span class="render-status" aria-live="polite"></span></div>';
}
function renderInspection(p){
  const report=p.inspection;if(!report)return "";
  const rows=[];
  for(const role of ["presenter","animation"]){
    (report[role]||[]).forEach(v=>rows.push({role,...v}));
  }
  if(report.reference)rows.push({role:"reference",...report.reference});
  return `<div class="inspection"><strong>Media inspection</strong><p class="hint">${report.summary?.successfully_inspected||0}/${report.summary?.total_files||0} files inspected · ${Number(report.summary?.total_duration_seconds||0).toFixed(1)} seconds total</p>${rows.map(v=>v.ok?`<div class="media-row"><b>${escapeHtml(v.role)}</b><span>${escapeHtml(v.file_name)}</span><span>${escapeHtml(v.duration_display)} · ${escapeHtml(v.resolution)} · ${escapeHtml(v.fps??"?")} fps · ${v.audio_present?"Audio":"No audio"}</span><small>${escapeHtml(v.video_codec||"")} · ${prettySize(v.size_bytes)}</small></div>`:`<div class="media-row error"><b>${escapeHtml(v.role)}</b><span>${escapeHtml(v.file_name||"File")}: ${escapeHtml(v.error)}</span></div>`).join("")}</div>`;
}
async function loadProjects(){
  const r=await fetch("/api/projects"); const items=await readApiResponse(r);
  if(!items.length){projectsEl.innerHTML='<p class="hint">No projects yet. Create your first one above.</p>';return;}
  projectsEl.innerHTML=items.map(p=>{
    const c=p.counts||{};
    const summary=`${c.presenter_clips ?? 1} presenter clip(s) · ${c.animation_clips ?? 1} animation clip(s) · 1 reference`;
    const inspected=Boolean(p.inspection);
    return `<div class="project"><div class="project-head"><strong>Project ${escapeHtml(p.project_id)}</strong><span class="status-tag">${escapeHtml(p.status||"uploaded")}</span></div><span class="hint">${summary}</span><p>${escapeHtml(p.instruction||"No editing instruction supplied.")}</p><button class="inspect-btn" data-project="${escapeHtml(p.project_id)}">${inspected?"Run inspection again":"Inspect media"}</button>${renderScriptWorkspace(p)}${renderInspection(p)}${p.inspection?`<button class="analyse-btn" data-project="${escapeHtml(p.project_id)}">${p.analysis?"Analyse again":"Analyse reference + transcribe speech"}</button>`:""}${renderAnalysis(p)}<p class="hint next-step">${escapeHtml(p.next_step||"")}</p></div>`;
  }).join("");
  projectsEl.querySelectorAll(".inspect-btn").forEach(btn=>btn.addEventListener("click",()=>inspectProject(btn.dataset.project,btn)));
  projectsEl.querySelectorAll(".analyse-btn").forEach(btn=>btn.addEventListener("click",()=>analyseProject(btn.dataset.project,btn)));
  projectsEl.querySelectorAll(".save-transcript-btn").forEach(btn=>btn.addEventListener("click",()=>saveTranscriptEdits(btn)));
  projectsEl.querySelectorAll(".save-script-btn").forEach(btn=>btn.addEventListener("click",()=>saveProjectScript(btn)));
  projectsEl.querySelectorAll(".build-plan-btn").forEach(btn=>btn.addEventListener("click",()=>buildEditPlan(btn)));
  projectsEl.querySelectorAll(".move-clip-btn").forEach(btn=>btn.addEventListener("click",()=>moveClip(btn)));
  projectsEl.querySelectorAll(".save-order-btn").forEach(btn=>btn.addEventListener("click",()=>saveClipOrder(btn)));
  projectsEl.querySelectorAll(".render-reel-btn").forEach(btn=>btn.addEventListener("click",()=>renderProjectReel(btn)));
  projectsEl.querySelectorAll(".animation-preview-btn").forEach(btn=>btn.addEventListener("click",()=>loadAnimationPreviews(btn)));
}
async function readApiResponse(response){
  const raw=await response.text();
  let data;
  try{data=raw?JSON.parse(raw):{};}catch{throw new Error(`Server returned a non-JSON response (HTTP ${response.status}). Check the app terminal for the backend error, then retry.`);}
  if(!response.ok)throw new Error(data.detail||`Request failed (HTTP ${response.status})`);
  return data;
}

async function saveProjectScript(btn){
 const panel=btn.closest(".script-workspace"), status=panel.querySelector(".script-save-status"), script=panel.querySelector(".project-script").value;
 btn.disabled=true;btn.textContent="Saving script…";status.textContent="";
 try{const response=await fetch("/api/projects/"+encodeURIComponent(btn.dataset.project)+"/script",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({script})});const data=await readApiResponse(response);status.textContent=data.message;await loadProjects();}
 catch(error){status.textContent="Could not save: "+error.message;btn.disabled=false;btn.textContent="Retry saving script";}
}



function moveClip(btn){
 const list=btn.closest(".clip-order-list"), row=btn.closest(".order-row");
 const rows=[...list.querySelectorAll(".order-row")], i=rows.indexOf(row), n=i+Number(btn.dataset.direction);
 if(n<0||n>=rows.length)return;
 if(n>i)row.after(rows[n]);else rows[n].before(row);
 [...list.querySelectorAll(".order-row")].forEach((r,k)=>{r.querySelector(".order-number").textContent=String(k+1);const b=r.querySelectorAll(".move-clip-btn");b[0].disabled=k===0;b[1].disabled=k===rows.length-1;});
}
async function saveClipOrder(btn){
 const panel=btn.closest(".clip-order-editor"),status=panel.querySelector(".order-save-status");
 const order=role=>[...panel.querySelector('.clip-order-list[data-role="'+role+'"]').querySelectorAll(".order-row")].map(r=>Number(r.dataset.originalIndex));
 btn.disabled=true;btn.textContent="Saving order…";
 try{
  const r=await fetch("/api/projects/"+encodeURIComponent(btn.dataset.project)+"/clip-order",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({presenter:order("presenter"),animation:order("animation")})});
  const d=await readApiResponse(r);status.textContent=d.message;await loadProjects();
 }catch(e){status.textContent="Could not save order: "+e.message;btn.disabled=false;btn.textContent="Retry saving order";}
}

async function buildEditPlan(btn){
 btn.disabled=true;btn.textContent="AI is planning the edit…";
 try{const r=await fetch("/api/projects/"+encodeURIComponent(btn.dataset.project)+"/auto-edit",{method:"POST"});const d=await readApiResponse(r);await loadProjects();}
 catch(e){alert("Could not build draft timeline: "+e.message);btn.disabled=false;btn.textContent="Retry AI edit plan";}
}
async function saveEditPlan(btn){
 const panel=btn.closest(".edit-plan"), status=panel.querySelector(".plan-save-status");
 const items=[...panel.querySelectorAll(".timeline-row")].map(row=>({visual_mode:row.querySelector(".timeline-visual").value,transition:row.querySelector(".timeline-transition").value,callout:row.querySelector(".timeline-callout").value}));
 btn.disabled=true;btn.textContent="Saving timeline…";
 try{const r=await fetch("/api/projects/"+encodeURIComponent(btn.dataset.project)+"/edit-plan",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({items})});const d=await readApiResponse(r);status.textContent=d.message;await loadProjects();}
 catch(e){status.textContent="Could not save: "+e.message;btn.disabled=false;btn.textContent="Retry saving timeline";}
}


async function renderProjectReel(btn){
 const panel=btn.closest(".edit-plan"),status=panel.querySelector(".render-status");
 btn.disabled=true;btn.textContent="Rendering Reel…";status.textContent="Applying portrait framing, captions, animation choices and smooth transitions. This may take several minutes.";
 try{
  const response=await fetch("/api/projects/"+encodeURIComponent(btn.dataset.project)+"/render",{method:"POST"});
  const data=await readApiResponse(response);
  status.textContent="Rendered "+data.render_summary.scenes_rendered+" scenes · "+data.render_summary.resolution+" · "+data.render_summary.frame_rate+" fps.";
  await loadProjects();
 }catch(error){status.textContent="Render failed: "+error.message;btn.disabled=false;btn.textContent="Retry rendering";}
}

async function saveTranscriptEdits(btn){
  const editor=btn.closest(".transcript-editor");
  const status=editor.querySelector(".save-status");
  const texts=[...editor.querySelectorAll(".transcript-edit")].map(input=>input.value);
  btn.disabled=true;btn.textContent="Saving corrections…";status.textContent="";
  try{
    const r=await fetch(`/api/projects/${encodeURIComponent(btn.dataset.project)}/transcription/edits`,{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({texts})
    });
    const d=await readApiResponse(r);
    status.textContent=d.message||"Saved.";
    await loadProjects();
  }catch(err){status.textContent=`Could not save: ${err.message}`;btn.disabled=false;btn.textContent="Retry saving corrections";}
}

async function loadAnimationPreviews(btn){
  const project=btn.closest(".project");
  const panel=project.querySelector(".animation-preview-panel");
  btn.disabled=true;btn.textContent="Extracting sample frames…";
  try{
    const response=await fetch("/api/projects/"+encodeURIComponent(btn.dataset.project)+"/animation-previews");
    const data=await readApiResponse(response);
    const saved=data.clips.map(function(clip){
      return '<div class="animation-clip-card"><b>'+escapeHtml(clip.file_name)+'</b><small>'+Number(clip.duration_seconds).toFixed(2)+' seconds</small><div class="animation-frames">'+clip.frames.map(function(frame){
        return '<figure><img src="'+frame.data_url+'" alt="Sample frame at '+frame.time_seconds+' seconds"><figcaption>'+frame.time_seconds+'s</figcaption></figure>';
      }).join('')+'</div><label>Describe what this animation shows<textarea class="animation-description" rows="3" maxlength="1000" placeholder="Example: linked list nodes connected by arrows; each node stores the next address"></textarea></label></div>';
    }).join('');
    panel.innerHTML='<div class="animation-preview-grid">'+saved+'</div><button class="save-animation-review-btn">Save descriptions & find transcript matches</button><span class="animation-save-status" aria-live="polite"></span>';
    const existing=btn.dataset.descriptions;
    if(existing){try{JSON.parse(existing).forEach(function(value,i){const field=panel.querySelectorAll(".animation-description")[i];if(field)field.value=value;});}catch{}}
    panel.querySelector(".save-animation-review-btn").addEventListener("click",function(){saveAnimationReview(btn.dataset.project,panel);});
    btn.textContent="Reload animation previews";
  }catch(error){panel.textContent="Could not load previews: "+error.message;btn.textContent="Retry animation previews";}
  finally{btn.disabled=false;}
}
async function saveAnimationReview(projectId,panel){
  const status=panel.querySelector(".animation-save-status");
  const button=panel.querySelector(".save-animation-review-btn");
  const descriptions=Array.from(panel.querySelectorAll(".animation-description")).map(function(field){return field.value;});
  button.disabled=true;button.textContent="Finding transcript matches…";
  try{
    const response=await fetch("/api/projects/"+encodeURIComponent(projectId)+"/animation-review",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({descriptions:descriptions})});
    const data=await readApiResponse(response);
    status.textContent=data.message+" Check the saved match suggestions after the project list reloads.";
    await loadProjects();
  }catch(error){status.textContent="Could not save: "+error.message;button.disabled=false;button.textContent="Retry matching";}
}

async function inspectProject(id,btn){
  btn.disabled=true;btn.textContent="Inspecting media…";
  try{
    const r=await fetch(`/api/projects/${encodeURIComponent(id)}/inspect`,{method:"POST"});
    const d=await readApiResponse(r);
    resultEl.hidden=false;resultEl.textContent=`Project ${id}: inspected ${d.inspection.summary.successfully_inspected} of ${d.inspection.summary.total_files} files. Total media duration: ${Number(d.inspection.summary.total_duration_seconds).toFixed(1)} seconds.`;
    await loadProjects();
  }catch(err){resultEl.hidden=false;resultEl.textContent=`Inspection error: ${err.message}`;btn.disabled=false;btn.textContent="Retry inspection";}
}
async function analyseProject(id,btn){
  btn.disabled=true;btn.textContent="Analysing reference and transcribing…";
  resultEl.hidden=false;resultEl.textContent="Analysing visual cut patterns and preparing speech transcription. On this laptop, CPU transcription may take a while if the optional model is installed.";
  try{
    const r=await fetch(`/api/projects/${encodeURIComponent(id)}/analyse`,{method:"POST"});
    const d=await readApiResponse(r);
    const t=d.analysis?.transcription||{};
    resultEl.textContent=t.status==="not_installed"?`Reference style analysis completed for ${id}. Speech transcription is not installed yet. See the README for the optional installation step.`:`Analysis completed for ${id}. Reference cuts: ${d.analysis?.reference_style?.detected_cut_count??0}. Transcript segments: ${t.segments?.length??0}.`;
    await loadProjects();
  }catch(err){resultEl.textContent=`Analysis error: ${err.message}`;btn.disabled=false;btn.textContent="Retry reference analysis";}
}
function selectedCount(name){return form.querySelector(`[name="${name}"]`).files.length;}
form.querySelectorAll('input[type="file"]').forEach(input=>{
  input.addEventListener("change",()=>{
    const label=input.closest("label");const old=label.querySelector(".file-count");if(old)old.remove();
    const count=input.files.length;const note=document.createElement("span");note.className="file-count hint";note.textContent=count?`${count} file(s) selected`:"No files selected";label.appendChild(note);
  });
});
form.addEventListener("submit",async e=>{
  e.preventDefault();
  if(!selectedCount("presenter_files")||!selectedCount("animation_files")){resultEl.hidden=false;resultEl.textContent="Please select at least one presenter clip and one animation clip.";return;}
  submit.disabled=true;submit.textContent="Saving clips…";resultEl.hidden=true;
  try{
    const r=await fetch("/api/projects",{method:"POST",body:new FormData(form)});const d=await readApiResponse(r);
    resultEl.hidden=false;resultEl.textContent=`Project ${d.project_id} created. Saved ${d.counts.presenter_clips} presenter clip(s), ${d.counts.animation_clips} animation clip(s), and 1 reference video locally. Select “Inspect media” on the project below to read each file's technical details.`;
    form.reset();form.querySelectorAll(".file-count").forEach(n=>n.remove());await loadProjects();
  }catch(err){resultEl.hidden=false;resultEl.textContent=`Error: ${err.message}`;}
  finally{submit.disabled=false;submit.textContent="Create editing project";}
});
document.querySelector("#refresh").addEventListener("click",loadProjects);
checkHealth();loadProjects();
