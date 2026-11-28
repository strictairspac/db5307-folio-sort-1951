import {heading, panel} from '../components/common/heading.js';
import {records} from '../components/common/records.js';
import {reservationLabels, slotLabels} from '../constants/workflow.js';
import {topic} from '../constants/project.js';
import {date, esc} from '../utils/dom.js';

function shelfGrid(slots) {
  return `<div class="shelf-grid" role="list">${slots.map(slot=>`<div role="listitem" class="shelf-slot" data-state="${esc(slot.state)}">
    <strong>${esc(slot.label)}</strong>
    ${slot.order_no ? `<span>${esc(slot.order_no)}</span>` : ''}
    ${slot.item_ref ? `<small>${esc(slot.item_ref)}</small>` : ''}
    <span class="status" data-state="${esc(slot.state)}">${esc(slotLabels[slot.state] || slot.state)}</span>
  </div>`).join('')}</div>`;
}

function canPlace(role) {
  return role==='operator' || role==='viewer';
}

function spanLabel(row) {
  return row.slots.length ? `${row.slots[0].label} – ${row.slots[row.slots.length-1].label}` : '未占位';
}

export function shelvesPage(state, identity) {
  const shelf = state.shelves || {slots:[], reservations:[], counts:{}};
  const selected = shelf.reservations.find(row=>row.id===identity) || shelf.reservations[0];
  const role = state.session.role;
  const prefillEvidence = state.reserveEvidence || '';
  const counts = [
    ['空闲架位', shelf.counts.free ?? 0], ['已预留', shelf.counts.held ?? 0],
    ['已签署固定', shelf.counts.signed ?? 0], ['等候整单', shelf.counts.waiting ?? 0],
  ].map(([label,value])=>`<div><dt>${esc(label)}</dt><dd>${esc(value)}</dd></div>`).join('');

  let actions = '';
  if (selected && role==='reviewer' && selected.status==='held') {
    actions += '<form id="sign-form" class="inline-form"><button>签署固定架位</button></form>';
  }
  if (selected && canPlace(role) && ['held','waiting'].includes(selected.status)) {
    actions += '<form id="reclaim-form" class="inline-form"><button class="secondary">回收预留</button></form>';
  }
  if (selected?.status==='signed') actions += '<p class="note">架位已随顺序单固定，不会到期，也不能回收。</p>';
  if (selected?.status==='expired') actions += '<p class="note">未签署即到期，架位已让出。</p>';

  const detail = selected ? `<h2>${esc(selected.order_no)}</h2>
    <dl><dt>状态</dt><dd><span class="status" data-state="${esc(selected.status)}">${esc(reservationLabels[selected.status] || selected.status)}</span></dd>
    <dt>件数</dt><dd>${esc(selected.item_count)}</dd>
    <dt>架位段</dt><dd>${esc(spanLabel(selected))}${selected.slots.length ? '' : '（等候连续空段）'}</dd>
    <dt>到期</dt><dd>${esc(date(selected.expires_at))}</dd>
    <dt>签署</dt><dd>${selected.signed_at ? esc(date(selected.signed_at)) : '—'}</dd></dl>
    ${actions}` : '<h2>架位预留</h2><p>按上架顺序单预留一段连续架位，每件一格。</p>';

  const occupancy = selected ? panel('占用明细', records(['顺位','馆藏件号','题名','架位'],
    selected.slots.map(slot=>[esc(slot.item_index), esc(slot.item_ref),
      esc((selected.items[slot.item_index-1]||{}).title || '—'), esc(slot.label)]),
    '尚未占用架位。')) : '';

  const rows = shelf.reservations.map(row=>[
    `<a href="#shelves/${row.id}">${esc(row.order_no)}</a>`,
    `<span class="status" data-state="${esc(row.status)}">${esc(reservationLabels[row.status] || row.status)}</span>`,
    esc(row.item_count), esc(spanLabel(row)), esc(date(row.expires_at)),
    row.signed_at ? esc(date(row.signed_at)) : '—']);

  const reserveForm = canPlace(role) ? panel('按顺序单预留架位', `
    <form id="reserve-form">
      <div class="field-grid">
        <label class="field"><span>顺序单号</span><input name="order_no" maxlength="64" placeholder="如 WX-20261121-AM" /></label>
        <label class="field"><span>预留请求键（重试保持不变）</span><input name="request_key" maxlength="80" placeholder="避免重复占位" /></label>
        <label class="field"><span>有效期（秒）</span><input name="ttl_seconds" type="number" min="1" max="604800" value="${esc(shelf.default_ttl_seconds || 900)}" required /></label>
        <label class="field"><span>顺序单证据编号（可选）</span><input name="evidence_id" type="number" min="1" value="${esc(prefillEvidence || '')}" placeholder="填编号则自动取已复核顺序单" /></label>
      </div>
      <label class="field data"><span>馆藏件号（每行一件，按上架顺序；选择证据时可留空）</span>
        <textarea name="items" rows="6" spellcheck="false" placeholder="BX-05&#10;BX-09&#10;BX-02"></textarea></label>
      <div class="actions form-actions"><button>提交预留</button></div>
    </form>`) : '';

  return `${heading(topic.modules[4], '整张顺序单落在同一段连续空架位上，每件一格；凑不出连续段时整单等候。')}
    <dl class="metrics">${counts}</dl>
    <div class="spread"><section>${panel('架位平面', shelfGrid(shelf.slots))}</section><aside class="brief">${detail}</aside></div>
    ${reserveForm}
    ${panel('预留记录', records(['顺序单','状态','件数','架位段','到期','签署'], rows, '尚无架位预留。'))}
    ${occupancy}`;
}

export function bindShelves(state, api, refresh, fail, identity) {
  const shelf = state.shelves || {reservations:[]};
  const selected = shelf.reservations.find(row=>row.id===identity) || shelf.reservations[0];
  state.reserveEvidence = null;
  const post = async(path)=>{
    try { await api(path, {method:'POST'}); await refresh(); }
    catch (error) { fail(error); }
  };
  document.getElementById('sign-form')?.addEventListener('submit', event=>{
    event.preventDefault();
    if (selected) void post(`/shelves/reservations/${selected.id}/sign`);
  });
  document.getElementById('reclaim-form')?.addEventListener('submit', event=>{
    event.preventDefault();
    if (selected) void post(`/shelves/reservations/${selected.id}/reclaim`);
  });
  document.getElementById('reserve-form')?.addEventListener('submit', async event=>{
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const text = String(form.get('items') || '').trim();
    const items = text ? text.split(/\r?\n/).map(line=>line.trim()).filter(Boolean) : null;
    const evidence = String(form.get('evidence_id') || '').trim();
    const orderNo = String(form.get('order_no') || '').trim();
    if (!evidence && !items) {
      fail(new Error('请填写顺序单号对应的馆藏件号，或填写顺序单证据编号。'));
      return;
    }
    const payload = {
      order_no: orderNo || (evidence ? `EV-${evidence}` : ''),
      request_key: String(form.get('request_key') || '').trim() || null,
      ttl_seconds: Number(form.get('ttl_seconds')),
      evidence_id: evidence ? Number(evidence) : null,
      items,
    };
    try {
      const result = await api('/shelves/reservations', {method:'POST', data:payload});
      location.hash = `shelves/${result.id}`;
      await refresh();
    } catch (error) { fail(error); }
  });
}
