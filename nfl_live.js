(() => {
  const manual = MANUAL_TIMES;
  const status = document.getElementById('quoteStatus');
  const fresh = document.getElementById('freshOnly');
  const originals = new Map();
  for (const group of groups) {
    const cells = group.rows[0].cells;
    originals.set(group, {cells: Array.from(cells).slice(1,7).map(c=>c.cloneNode(true)),
      gap:group.dataset.gap, displayed:group.dataset.displayedGap, archived:group.dataset.archived});
  }
  function note(cell, text, warn=false) {
    const el=document.createElement('small');
    el.textContent=text;
    if(warn) el.className='archived-price';
    cell.append(el);
  }
  function mark(group, label, source='') {
    const cell=group.rows[0].cells[5];
    group.dataset.freshness=label;
    group.dataset.archived='false';
    note(cell,source+label,label==='Stale');
    const tag=cell.lastElementChild;
    tag.style.color={Current:'#12653b',Recent:'#4b5c70',Stale:'#975108'}[label];
    tag.style.fontWeight='600';
    if(label==='Recent') group.rows[0].cells[6].style.background='#f1f5f9';
  }
  let payload=null, received=0, timer, busy=false;
  function update() {
    clearTimeout(timer);
    const now=payload ? payload.at+(Date.now()-received)/1000 : Date.now()/1000;
    let next=Infinity, scheduled=0, recent=0, stale=0, missing=0;
    for (const group of groups) {
      const ds=group.dataset, row=group.rows[0], cells=row.cells, base=originals.get(group);
      const info=payload?.items[ds.game];
      delete ds.freshness;
      if (!info && !base.gap && !group.querySelector('.reading')) continue;
      const team=cells[2].textContent.trim();
      const q=info?.answers?.[team];
      const saved=Date.parse(manual[ds.id])/1000;
      const started=info && (now>=info.kickoff || info.status==='Started');
      const detail=group.rows[1].cells[0];
      detail.querySelector('.reading')?.remove();
      base.cells.forEach((cell,i)=>{if(i!==1) cells[i+1].replaceWith(cell.cloneNode(true))});
      ds.gap=''; ds.displayedGap=base.displayed; ds.archived=base.archived;
      if(info && !started) next=Math.min(next,info.kickoff);
      function classify(current, stamp) {
        if(current) return 'Current';
        const deadline=stamp+info.staleAfter;
        if(now>deadline) return 'Stale';
        next=Math.min(next,deadline);
        return 'Recent';
      }
      if (!q || started || now>=info.until || saved>Date.parse(q.received)/1000) {
        const current=!!(base.gap && info && !started && now<info.until && now<saved+300);
        if(current) {
          ds.gap=base.gap;
          next=Math.min(next,saved+300,info.until);
        } else if(base.displayed) ds.archived='true';
        if(info && !started && !q) missing++;
        if(base.gap || info) {
          if(!started && info && now<info.until && saved && base.displayed && (q || base.gap)) {
            mark(group,classify(current,saved),'Manual · ');
            next=Math.min(next,info.until);
          } else {
            const label=started?'Started':!info?'Saved only':now>=info.until?'Forecast or schedule stale':
              info.status==='Scheduled'?'Insufficient depth':info.status;
            note(cells[5],label,true);
          }
          if(base.gap && saved) note(cells[5],new Date(saved*1000).toLocaleString('en-US',{timeZone:'America/Chicago'}));
        }
        continue;
      }
      const current=now<q.expires;
      scheduled++;
      next=Math.min(next,info.until);
      const label=classify(current,Date.parse(q.received)/1000);
      if(current) next=Math.min(next,q.expires);
      else if(label==='Recent') recent++;
      else stale++;
      ds.archived='false'; ds.displayedGap=q.gap; ds.gap=current?q.gap:'';
      cells[1].querySelector('small').textContent=base.cells[0].querySelector('small').textContent.includes('Neutral')?'Neutral · Scheduled':'Scheduled';
      const badge=document.createElement('span');
      badge.className='contract'; badge.textContent=q.contract; cells[3].replaceChildren(badge);
      for (const [index,key] of [[4,'value'],[5,'price'],[6,'gap']]) {
        cells[index].dataset.sort=q[key]; cells[index].textContent=q[key+'Text'];
      }
      cells[6].className='num gap '+(!current?'archived-gap':+q.gap>0?'positive':+q.gap<0?'negative':'');
      mark(group,label);
      note(cells[5],q.stamp);
      const p=document.createElement('p');
      p.className='reading';
      p.textContent='Scheduled quote · '+q.ticker+' · '+q.contract+' · '+q.stamp+
        ' · ELWAY '+info.forecast+' · Before fee '+q.before+' · Estimated fee '+q.fee+
        ' · After fee '+q.gapText+'. Saved comparison and activity follow below.';
      detail.prepend(p);
    }
    sortRows(); filter();
    status.textContent=payload ? 'Checked '+payload.checked+' · '+scheduled+' scheduled outcomes · '+
      (scheduled-recent-stale)+' current · '+recent+' recent · '+stale+' stale · '+missing+' unavailable' : 'Scheduled prices unavailable. Showing saved comparisons. Reload the sheet to retry.';
    if(Number.isFinite(next)) timer=setTimeout(update, Math.max(50,(next-now)*1000+10));
  }
  async function poll() {
    if(busy) return;
    busy=true;
    const start=Date.now();
    try {
      const result=await fetch('/api/nfl/sheet-quotes?page=PAGE_TOKEN',
        {cache:'no-store',signal:AbortSignal.timeout(15000)});
      if(!result.ok) throw Error();
      const body=await result.json();
      if(!body.items || !body.at) throw Error();
      payload=body; received=start;
    } catch {payload=null}
    finally {busy=false; update()}
  }
  fresh.addEventListener('change',filter);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden) return poll()});
  poll(); setInterval(()=>{if(!document.hidden) return poll()},60000);
})();
