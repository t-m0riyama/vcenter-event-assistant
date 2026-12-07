import { chromium } from '@playwright/test'
const BASE='http://127.0.0.1:9431'
const b=await chromium.launch()
for (const vp of [[1440,900],[1366,768],[390,844]]) {
  const ctx=await b.newContext({viewport:{width:vp[0],height:vp[1]},locale:'ja-JP',timezoneId:'Asia/Tokyo'})
  const p=await ctx.newPage(); await p.goto(BASE+'/')
  await p.getByLabel('ユーザー名').fill('audit-admin'); await p.getByLabel('パスワード').fill('audit-admin-password'); await p.getByRole('button',{name:'ログイン'}).click()
  await p.getByRole('button',{name:/アカウントメニュー/}).waitFor(); await p.waitForTimeout(1500)
  const y=async(t)=>{const l=p.getByText(t,{exact:false}).first(); const bb=await l.boundingBox().catch(()=>null); return bb?Math.round(bb.y):null}
  console.log(vp[0],'summary: 要注意イベント y=',await y('要注意イベント（上位）'),'高 CPU y=',await y('高 CPU ホスト'))
  await p.goto(BASE+'/#/timeline'); await p.waitForTimeout(3500)
  const r=await p.evaluate(()=>{
    const q=(s)=>document.querySelector(s); const out={}
    const hdr=[...document.querySelectorAll('*')].find(e=>getComputedStyle(e).position==='sticky'&&e.getBoundingClientRect().height>60&&e.innerText.includes('次にすること'))
    out.sticky=hdr?{cls:hdr.className,h:Math.round(hdr.getBoundingClientRect().height),top:Math.round(hdr.getBoundingClientRect().top)}:null
    const find=(t)=>{const e=[...document.querySelectorAll('h2,h3,h4')].find(h=>h.innerText.includes(t)&&h.getBoundingClientRect().height>0);return e?Math.round(e.getBoundingClientRect().top+scrollY):null}
    out.clues=find('自動で見つけた手掛かり'); out.list=find('出来事の一覧'); out.save=find('調査の保存と共有'); out.chart=find('件数の推移')
    return out})
  console.log(vp[0],'timeline',JSON.stringify(r))
  if(vp[0]===390){ await p.goto(BASE+'/#/events'); await p.waitForTimeout(1500); console.log('events390 scrollWidth',await p.evaluate(()=>[document.documentElement.scrollWidth,innerWidth, [...document.querySelectorAll('*')].filter(e=>e.getBoundingClientRect().right>innerWidth+1&&e.getBoundingClientRect().width>0).slice(0,5).map(e=>e.tagName+'.'+e.className)])) ; await p.screenshot({path:'out/イベント_390b.png'})}
  await ctx.close()
}
await b.close()
