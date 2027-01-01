const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const path=fs.existsSync('home_assistant/jarvis_ui/www/jarvis/jarvis-household.js')?'home_assistant/jarvis_ui/www/jarvis/jarvis-household.js':'jarvis_ui/www/jarvis/jarvis-household.js';
const registry=new Map();
vm.runInNewContext(fs.readFileSync(path,'utf8').replace(/^import .*;\r?\n/gm,''),{
 HTMLElement:class {attachShadow(){this.shadowRoot={};}},customElements:{whenDefined:()=>({then:fn=>fn()}),get:n=>registry.get(n),define:(n,c)=>registry.set(n,c)},Date,setInterval,clearInterval,document:{hidden:false}});
const card=new (registry.get('jarvis-household-card'))();card.section='assistant';

// The optional input is a fictional read-only overview from an isolated local rehearsal.
async function check(){
 class PreviousCard {get uiRevision(){return 2026110204;}}
 const existing=new PreviousCard();
 registry.set('jarvis-household-card',PreviousCard);
 vm.runInNewContext(fs.readFileSync(path,'utf8').replace(/^import .*;\r?\n/gm,''),{
  HTMLElement:class {},customElements:{whenDefined:()=>({then:fn=>fn()}),get:n=>registry.get(n)},Date});
 assert.equal(existing.uiRevision,card.uiRevision);
 assert.ok(existing.uiRevision>2026110204);
 assert.equal(typeof existing.maintenanceCards,'function');
 assert.match(fs.readFileSync('custom_components/jarvis_conversation/__init__.py','utf8'),/jarvis-household\.js\?v=045233/);
 assert.equal(card.maintenanceCards({enabled:true}).length,0);
 assert.equal(card.maintenanceCards({enabled:false,monitor_available:true}).length,0);
 assert.match(card.maintenanceCards({enabled:true,monitor_available:true})[0].lines[0],/No checks linked/);
 const monitor={last:{at:'2026-01-01T12:00:00+00:00',passed:4,total:5,reason:'scheduled',
   successful:['Three supplies'],failed:['Long supply list']},recurring:{slow:2,unknown:3},queued:true};
 const workspace={enabled:true,monitor,mode:'Isolated',cases:[]};
 let cards=card.maintenanceCards(workspace);
 assert.match(cards[0].lines.join(' '),/13:00.*4 of 5.*Failed · Long supply list.*Passed · Three supplies.*queued/);
 assert.match(cards[1].lines[0],/5 seconds or more · 2/);
 assert.ok(!JSON.stringify(cards).includes('unknown'));
 monitor.investigating='Supply wording';
 assert.match(card.maintenanceCards(workspace)[0].lines.join(' '),/Investigating · Supply wording/);
 if(!process.argv.includes('--rehearsal'))return;
 const data=JSON.parse(fs.readFileSync(0,'utf8'));
 const work=data.assistant.development_workspace;
 const pending=work.pending_review;
 assert.ok(pending);
 let calls=0;
 card.render=()=>{};
 card.isConnected=true;
 card._hass={callWS:async msg=>{
   assert.equal(msg.type,'jarvis_conversation/household');
   assert.equal(msg.period,'today');
   calls++;
   return data;
 }};
 await card.load();
 cards=card.cards();
 assert.equal(calls,1);
 assert.equal(cards[0].devId,pending);
 assert.match(cards[0].title,/Ready for your review/);
 assert.equal(cards.filter(c=>c.devId===pending).length,1);
 assert.match(cards[1].lines.join(' '),/4 of 5.*Long supply list/);
 assert.ok(cards[0].patch);
 const lines=cards[0].lines.join(' ');
 const ref=lines.match(/Approve review (W[0-9a-f]{12} [0-9a-f]{16})/)[1];
 assert.equal(ref.split(' ')[0],pending);
 assert.ok(lines.includes('Decline review '+ref));
 assert.ok(lines.includes('Neither action installs code'));
}
check().then(()=>console.log('Repair monitor PASS')).catch(()=>{console.error('Repair monitor check failed');process.exitCode=1;});
