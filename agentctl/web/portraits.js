'use strict';

// The atlas contains Vitreum's opal, glacier, ember and graphite droplet renders.
const materialCell = 144;

function expression(status, spacing) {
  const lids = svg('g', {class: 'droplet-eyes', fill: '#272932'});
  for (const side of [-1, 1]) {
    const x = 32 + side * spacing, y = 32;
    if (status === 'completed' || status === 'interrupted' || status === 'cancelled') {
      const rise = status === 'completed' ? -3.5 : 1.4;
      lids.append(svg('path', {d: `M${x-2.8} ${y}q2.8 ${rise} 5.6 0`, fill: 'none', stroke: '#292a32',
        'stroke-width': 1.9, 'stroke-linecap': 'round'}));
    } else {
      const worried = ['failed', 'blocked', 'scope_violation'].includes(status);
      const eye = svg('g', {transform: `rotate(${worried ? -side * 22 : 0} ${x} ${y})`});
      eye.append(svg('ellipse', {cx: x, cy: y, rx: 2.9, ry: status === 'running' ? 4.5 : 3.4}));
      eye.append(svg('circle', {cx: x - .8, cy: y - 1.35, r: .85, fill: '#fff'}));
      lids.append(eye);
    }
  }
  if (['completed', 'idle', 'running'].includes(status)) {
    lids.append(svg('path', {d: 'M28 37 Q32 42 36 37', fill: 'none', stroke: '#292a32',
      'stroke-width': 2, 'stroke-linecap': 'round'}));
  }
  return lids;
}

function agentPortrait(identity, status) {
  let seed = 2166136261;
  for (const char of identity) seed = Math.imul(seed ^ char.codePointAt(0), 16777619) >>> 0;
  const root = svg('svg', {viewBox: '0 0 64 64', class: 'agent-portrait ' + status, 'aria-hidden': true});
  const material = seed % 4;
  const body = svg('g', {class: 'droplet-body'});
  const crop = svg('svg', {x: 0, y: 0, width: 64, height: 64, overflow: 'hidden',
    viewBox: `${material * materialCell} 0 ${materialCell} ${materialCell}`});
  crop.append(svg('image', {href: '/droplets.webp', width: 4 * materialCell, height: materialCell}));
  body.append(crop, expression(status, 6.5));
  root.append(body);
  return root;
}

function brandPortrait() {
  return agentPortrait('glass-mascot', 'idle');
}

function jobPortraitId(job) { return job.backend + '/' + job.name; }

function setPortrait(host, identity, status) {
  const key = JSON.stringify([identity, status]);
  if (host.dataset.portrait !== key) {
    host.replaceChildren(agentPortrait(identity, status));
    host.dataset.portrait = key;
  }
}
