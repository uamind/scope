const fs = require('fs');
const html = fs.readFileSync('exports/target_qmxsportseducation/entry.html', 'utf8');
const script = html.match(/<script[^>]*>([\s\S]*?)<\/script>/i)[1];
const vm = require('vm');
const writes = [];
const appends = [];
const navigations = [];
const sandbox = {
  console,
  window: {},
  location: {
    href: 'https://cdn.qmxsportseducation.com/K2CTY8/VRalDM/938K1qzFi?token=x',
    replace(v){navigations.push(['replace', v]); this.href = v;},
    assign(v){navigations.push(['assign', v]); this.href = v;}
  },
  document: {
    write(v){writes.push(String(v));},
    writeln(v){writes.push(String(v));},
    createElement(tag){
      const el = {tagName: tag, attrs: {}, style: {}, setAttribute(k,v){this.attrs[k]=String(v);}, appendChild(c){appends.push(['appendChild', tag, c]);}};
      Object.defineProperty(el, 'src', {get(){return this.attrs.src}, set(v){this.attrs.src=String(v); appends.push(['setsrc', tag, v]);}});
      Object.defineProperty(el, 'href', {get(){return this.attrs.href}, set(v){this.attrs.href=String(v); appends.push(['sethref', tag, v]);}});
      return el;
    },
    getElementsByTagName(){return [{appendChild(el){appends.push(['head.appendChild', el.tagName, el.attrs]);}}];},
    head: {appendChild(el){appends.push(['head.appendChild', el.tagName, el.attrs]);}},
    body: {appendChild(el){appends.push(['body.appendChild', el.tagName, el.attrs]);}}
  },
  setTimeout(fn){ if (typeof fn === 'function') fn(); },
  setInterval(){},
  clearInterval(){},
};
sandbox.window = sandbox;
try {
  vm.runInNewContext(script, sandbox, {timeout: 3000});
} catch (e) {
  console.error('EXEC_ERROR', e && e.stack || e);
}
console.log(JSON.stringify({writes, appends, navigations, locationHref: sandbox.location.href}, null, 2));
