# -*- coding: utf-8 -*-
"""生成 2026-12-16 午间复盘 HTML（边风炜技术框架，纯 SVG 图，无外链）"""
import json

BASE = r'D:/mystock/solo'
OUT = r'C:/Users/kongx/WorkBuddy/main/Claw/午间复盘-边风炜技术-20261216.html'

minute = json.load(open(BASE + r'/_minute_1216.json'))
daily = json.load(open(BASE + r'/_daily_1216.json'))

C_UP='#c0392b'; C_DN='#1e8449'; C_LINE='#2f6fed'; C_GRID='#eef0f2'; C_TXT='#86909c'; C_AXIS='#f0f1f3'
NAMES={'sh000001':'上证指数','sz399006':'创业板指','sh000688':'科创50'}
LIVE={'sh000001':3632.17,'sz399006':2371.70,'sh000688':1361.67}


def esc(s):
    return str(s).replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')


def ema(vals,n):
    k=2/(n+1); e=vals[0]; out=[e]
    for v in vals[1:]: e=v*k+e*(1-k); out.append(e)
    return out


def minute_svg(code, title, w=900, h=420):
    d = minute[code]; pre = d['pre']; pts = d['pts']
    L,R,T,B = 60,886,34,300; VB=320; VBOT=388
    pmin = min(p[1] for p in pts); pmax = max(p[1] for p in pts)
    span = max(abs(pmin-pre), abs(pmax-pre))*1.15 or 1
    lo, hi = pre-span, pre+span
    n = len(pts)
    X=lambda i: L+(R-L)*i/(n-1)
    Y=lambda p: T+(B-T)*(hi-p)/(hi-lo)
    out=[f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">',
         f'<rect width="{w}" height="{h}" fill="#ffffff"/>',
         f'<text x="12" y="20" font-size="13" font-weight="bold" fill="#1f2937">{esc(title)}</text>']
    for k in range(5):
        p=hi-(hi-lo)*k/4; y=Y(p); pct=(p/pre-1)*100
        out.append(f'<line x1="{L}" y1="{y:.1f}" x2="{R}" y2="{y:.1f}" stroke="{C_AXIS}" stroke-width="1"/>')
        out.append(f'<text x="{L-4}" y="{y+3:.1f}" font-size="10" fill="{C_TXT}" text-anchor="end">{p:.0f}</text>')
        out.append(f'<text x="{R+4}" y="{y+3:.1f}" font-size="10" fill="{C_TXT}" text-anchor="start">{pct:+.1f}%</text>')
    yp=Y(pre)
    out.append(f'<line x1="{L}" y1="{yp:.1f}" x2="{R}" y2="{yp:.1f}" stroke="{C_TXT}" stroke-width="1" stroke-dasharray="5,4"/>')
    out.append(f'<text x="{L+4}" y="{yp-4:.1f}" font-size="10" fill="{C_TXT}">昨收 {pre:.2f}</text>')
    plist=' '.join(f'{X(i):.1f},{Y(p[1]):.1f}' for i,p in enumerate(pts))
    color=C_UP if pts[-1][1]>=pre else C_DN
    out.append(f'<polygon points="{plist} {X(n-1):.1f},{B} {X(0):.1f},{B}" fill="#fdecec" opacity="0.5"/>')
    out.append(f'<polyline points="{plist}" fill="none" stroke="{color}" stroke-width="1.8"/>')
    # 量柱（腾讯分钟第3位为成交量）
    vmax=max((p[2] for p in pts),default=1) or 1
    bw=(R-L)/n*0.62
    for i,p in enumerate(pts):
        pc=p[1] if i==0 else p[1]-pts[i-1][1]
        vc=C_UP if pc>=0 else C_DN
        vh=(VBOT-VB)*(p[2]/vmax)
        out.append(f'<rect x="{X(i)-bw/2:.1f}" y="{VBOT-vh:.1f}" width="{bw:.1f}" height="{vh:.1f}" fill="{vc}" opacity="0.75"/>')
    imin=min(range(n),key=lambda i:pts[i][1]); imax=max(range(n),key=lambda i:pts[i][1])
    tmin=pts[imin][0]; tmax=pts[imax][0]
    out.append(f'<circle cx="{X(imin):.1f}" cy="{Y(pts[imin][1]):.1f}" r="3.4" fill="{C_DN}"/>')
    out.append(f'<text x="{X(imin):.1f}" y="{Y(pts[imin][1])+16:.1f}" font-size="10.5" fill="{C_DN}" text-anchor="middle">{tmin[:2]}:{tmin[2:]} 低 {pts[imin][1]:.0f}</text>')
    out.append(f'<circle cx="{X(imax):.1f}" cy="{Y(pts[imax][1]):.1f}" r="3.4" fill="{C_UP}"/>')
    out.append(f'<text x="{X(imax):.1f}" y="{Y(pts[imax][1])-8:.1f}" font-size="10.5" fill="{C_UP}" text-anchor="middle">{tmax[:2]}:{tmax[2:]} 高 {pts[imax][1]:.0f}</text>')
    lastp=pts[-1][1]; lastpct=(lastp/pre-1)*100
    out.append(f'<circle cx="{X(n-1):.1f}" cy="{Y(lastp):.1f}" r="3.6" fill="{color}"/>')
    out.append(f'<text x="{R-4}" y="{Y(lastp)-8:.1f}" font-size="11" font-weight="bold" fill="{color}" text-anchor="end">11:30 {lastp:.2f} {lastpct:+.2f}%</text>')
    for t in ['0930','1030','1130']:
        idx=next((i for i,p in enumerate(pts) if p[0]==t),None)
        if idx is not None: out.append(f'<text x="{X(idx):.1f}" y="{VBOT+14}" font-size="10" fill="{C_TXT}" text-anchor="middle">{t[:2]}:{t[2:]}</text>')
    out.append(f'<text x="12" y="{h-6}" font-size="10" fill="#9ca3af">上：分时价格（左价格/右涨跌幅）　下：每分钟量柱（红涨绿跌）· 早盘杀跌、10:40后单边走高</text>')
    out.append('</svg>')
    return ''.join(out)


def daily_svg(code, title, w=900, h=430):
    """日K + MA5/MA10/MA20 + 成交量 + MACD —— 边风炜技术图"""
    rows=daily[code][-40:].copy()
    rows.append(('12-16午',LIVE[code],LIVE[code],LIVE[code],LIVE[code],0))
    closes=[r[4] for r in rows]; vols=[r[5] for r in rows]
    n=len(rows)
    def ma(k,i):
        if i+1<k: return None
        return sum(closes[i-k+1:i+1])/k
    dif=[a-b for a,b in zip(ema(closes,12),ema(closes,26))]
    dea=ema(dif,9); macd=[(a-b)*2 for a,b in zip(dif,dea)]
    L,R=60,886; KT,KB=34,250; VT,VB=262,320; MT,MB=332,402
    hi=max(r[2] for r in rows); lo=min(r[3] for r in rows)
    span=hi-lo or 1; hi+=span*0.06; lo-=span*0.06
    slot=(R-L)/n; bw=slot*0.58
    Y=lambda p: KT+(KB-KT)*(hi-p)/(hi-lo)
    out=[f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">',
         f'<rect width="{w}" height="{h}" fill="#ffffff"/>',
         f'<text x="12" y="20" font-size="13" font-weight="bold" fill="#1f2937">{esc(title)}</text>']
    for k in range(5):
        p=hi-(hi-lo)*k/4; y=Y(p)
        out.append(f'<line x1="{L}" y1="{y:.1f}" x2="{R}" y2="{y:.1f}" stroke="{C_AXIS}" stroke-width="1"/>')
        out.append(f'<text x="{L-4}" y="{y+3:.1f}" font-size="10" fill="{C_TXT}" text-anchor="end">{p:.0f}</text>')
    # K线
    for i,r in enumerate(rows):
        d,o,hh,ll,cc=r[0],r[1],r[2],r[3],r[4]; cx=L+slot*(i+0.5)
        up=cc>=o; col=C_UP if up else C_DN
        out.append(f'<line x1="{cx:.1f}" y1="{Y(hh):.1f}" x2="{cx:.1f}" y2="{Y(ll):.1f}" stroke="{col}" stroke-width="1"/>')
        y1,y2=Y(max(o,cc)),Y(min(o,cc))
        out.append(f'<rect x="{cx-bw/2:.1f}" y="{y1:.1f}" width="{bw:.1f}" height="{max(y2-y1,1.6):.1f}" fill="{col if not up else "#ffffff"}" stroke="{col}" stroke-width="1"/>')
    # 均线 MA5/MA10/MA20
    for k,col in [(5,'#e67e22'),(10,'#8e44ad'),(20,'#2980b9')]:
        pts=[(L+slot*(i+0.5),Y(ma(k,i))) for i in range(n) if ma(k,i)]
        if len(pts)>1:
            out.append(f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x,y in pts)}" fill="none" stroke="{col}" stroke-width="1.3" opacity="0.9"/>')
            out.append(f'<text x="{R+2:.1f}" y="{pts[-1][1]:.1f}" font-size="9" fill="{col}">M{k}</text>')
    # 成交量
    vmax=max(vols[:-1]) or 1
    for i in range(n):
        cx=L+slot*(i+0.5); vh=(VB-VT)*(vols[i]/vmax)
        col=C_UP if closes[i]>=(rows[i][1]) else C_DN
        out.append(f'<rect x="{cx-bw/2:.1f}" y="{VB-vh:.1f}" width="{bw:.1f}" height="{vh:.1f}" fill="{col}" opacity="0.55"/>')
    out.append(f'<text x="12" y="{VT-3}" font-size="9.5" fill="{C_TXT}">成交量</text>')
    # MACD
    mmax=max([abs(x) for x in macd]+[abs(x) for x in dif]+[abs(x) for x in dea]) or 1
    my=lambda v: (MT+MB)/2 - (MB-MT)/2*(v/mmax)
    out.append(f'<line x1="{L}" y1="{my(0):.1f}" x2="{R}" y2="{my(0):.1f}" stroke="{C_AXIS}" stroke-width="1"/>')
    for i in range(n):
        cx=L+slot*(i+0.5); v=macd[i]; y0=my(0); y1=my(v)
        col=C_UP if v>=0 else C_DN
        out.append(f'<rect x="{cx-bw/2:.1f}" y="{min(y0,y1):.1f}" width="{bw:.1f}" height="{max(abs(y1-y0),1):.1f}" fill="{col}" opacity="0.75"/>')
    for arr,col in [(dif,'#e67e22'),(dea,'#2980b9')]:
        out.append(f'<polyline points="{" ".join(f"{L+slot*(i+0.5):.1f},{my(arr[i]):.1f}" for i in range(n))}" fill="none" stroke="{col}" stroke-width="1.2"/>')
    out.append(f'<text x="12" y="{MT-3}" font-size="9.5" fill="{C_TXT}">MACD(12,26,9)　橙=DIF 蓝=DEA　红柱放大=动能增强</text>')
    # 最新标注
    cx=L+slot*(n-0.5); cc=closes[-1]
    out.append(f'<circle cx="{cx:.1f}" cy="{Y(cc):.1f}" r="3.4" fill="{C_LINE}"/>')
    out.append(f'<text x="{cx-4:.1f}" y="{Y(cc)+16:.1f}" font-size="10.5" font-weight="bold" fill="{C_LINE}" text-anchor="end">午盘 {cc:.0f}</text>')
    for i in range(0,n,6):
        cx=L+slot*(i+0.5); d=rows[i][0][:5]
        out.append(f'<text x="{cx:.1f}" y="{KB+14}" font-size="9" fill="{C_TXT}" text-anchor="middle">{d}</text>')
    out.append(f'<text x="12" y="{h-5}" font-size="9.5" fill="#9ca3af">近40交易日 · MA5橙/MA10紫/MA20蓝 · 最后一根为12-16午盘实时（量柱0）</text>')
    out.append('</svg>')
    return ''.join(out)


svg_sh=minute_svg('sh000001','上证指数分时 · 12-16 上午：低开探底 -0.56% → 11:30 翻红收 +0.13%')
svg_cy=minute_svg('sz399006','创业板指分时 · 12-16 上午：探底 -1.11% → 单边走高收 +1.83%')
svg_dk_sh=daily_svg('sh000001','上证指数日K + 均线 + MACD · 站在20日线上、5日线下方，MACD金叉红柱收窄')
svg_dk_cy=daily_svg('sz399006','创业板指日K + 均线 + MACD · 站上5日与20日线，MACD金叉红柱放大')

html=f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>午间复盘（边风炜技术框架）——2026-12-16</title>
<style>
body{{margin:0;background:#f4f5f7;color:#1d2129;font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;line-height:1.75}}
.wrap{{max-width:880px;margin:0 auto;padding:18px 14px 60px}}
.card{{background:#fff;border-radius:12px;padding:20px 22px;margin-bottom:14px;box-shadow:0 1px 4px rgba(0,0,0,.05)}}
h1{{font-size:22px;margin:0 0 4px;color:#1d2129}}
h2{{font-size:17px;margin:0 0 12px;color:#1d2129;border-left:4px solid #c0392b;padding-left:10px}}
h3{{font-size:14.5px;margin:14px 0 6px;color:#2f6fed}}
.sub{{color:#86909c;font-size:12.5px;margin-bottom:14px}}
.tldr{{background:linear-gradient(135deg,#fff 0%,#fdf4f0 100%)}}
em{{font-style:normal;color:#c0392b;font-weight:700}}
.g{{color:#1e8449;font-weight:700}}
table{{width:100%;border-collapse:collapse;font-size:12.5px;margin:6px 0}}
th,td{{padding:7px 5px;border-bottom:1px solid #eef0f2;text-align:center}}
th{{background:#f7f8fa;color:#4e5969;font-weight:600}}
.up{{color:#c0392b}} .dn{{color:#1e8449}}
.pts{{font-size:13.5px}} .pts li{{margin:7px 0}}
.tag{{display:inline-block;background:#fdf2f2;color:#c0392b;font-size:11px;padding:2px 8px;border-radius:10px;margin-right:6px}}
.note{{background:#f7f8fa;border-left:3px solid #86909c;padding:9px 12px;font-size:12px;color:#4e5969;margin-top:10px}}
.chart{{margin:8px 0 4px}}
.disc{{font-size:11px;color:#9ca3af;text-align:center;margin-top:20px;line-height:1.6}}
</style>
</head>
<body>
<div class="wrap">
<div class="card tldr">
<h1>午间复盘 · 2026-12-16（周三）</h1>
<div class="sub">按边风炜「量、价、时、空」技术框架 · 数据截至 11:30 午盘收盘 · 午盘读数属早期预警（与收盘一致率约五六成）</div>
<h3>一句话定调</h3>
<p class="pts">今天是典型的<em>「量价齐升」下的探底回升</em>——早盘借隔夜外围杀跌挖坑（上证 -0.56%、创业板 -1.11%、科创50 -1.50%），10:40 后买盘持续进场，午盘三大指数全部翻红，<em>创业板 +1.83%、科创50 +1.33%</em>领涨。按边风炜量价八法，这属于「价跌量增见底→量价齐升」的强势结构；技术上创业板已站上 5 日与 20 日线、MACD 金叉红柱放大，<em>形态最强的信号出现在创业板</em>。但上证仍在 5 日线下方、深度低于 60 日线，广度仅 42.2%（跌多涨少），说明是<em>科技成长拉动的结构性行情</em>，不是全面普涨。</p>
</div>

<div class="card">
<h2>一、量价时空：边氏四要素拆解</h2>
<table>
<tr><th>要素</th><th>今日读数</th><th>边氏解读</th></tr>
<tr><td><b>量</b></td><td>半日 9092 亿，5日均 <span class="up">+9.4pp</span> 改善</td><td>放量上攻，非缩量反弹；量能配合价格回升，属「量价齐升」</td></tr>
<tr><td><b>价</b></td><td>午盘 上证 <span class="up">+0.13%</span> / 创业板 <span class="up">+1.83%</span> / 科创50 <span class="up">+1.33%</span></td><td>低开高走、收在日内高位区，日内重心持续上移</td></tr>
<tr><td><b>时</b></td><td>9:47 见底 → 10:40 转强 → 11:23 冲高</td><td>杀跌集中在早盘一小时，之后全天修复，时间上「先抑后扬」</td></tr>
<tr><td><b>空</b></td><td>上证距 60 日线约 -1.7%；创业板 +1.83% 已近 20 日线上方</td><td>中期空间仍未打开（均在 60 日线下方），短线空间先修复</td></tr>
</table>
<div class="note">边风炜量价八法对照：①量价齐升（稳步攀升）✓ 今日属于此类；需警惕后续若出现「量增价稳」则进头部区、「放量下跌破位」当日止损。今日未见量价背离，结构健康。</div>
</div>

<div class="card">
<h2>二、指数与均线位置（趋势行情以技术为主）</h2>
<table>
<tr><th>指数</th><th>午盘</th><th>5日线</th><th>20日线</th><th>60日线</th><th>MACD</th></tr>
<tr><td>上证</td><td class="up">3632 +0.13%</td><td class="dn">跌破 3635</td><td class="up">站上 3604</td><td class="dn">跌破 3693</td><td>金叉·红柱收窄 16.1→14.1</td></tr>
<tr><td>创业板</td><td class="up">2372 +1.83%</td><td class="up">站上 2336</td><td class="up">站上 2341</td><td class="dn">跌破 2635</td><td>金叉·红柱放大 23.1→28.1</td></tr>
<tr><td>科创50</td><td class="up">1362 +1.33%</td><td class="up">站上 1355</td><td class="up">站上 1323</td><td class="up">站上 1360</td><td>金叉·红柱收窄 8.1→6.9</td></tr>
</table>
<p class="pts">边氏要点：<b>牛市最快的涨法是贴着 5 日线走</b>，个股回踩 20 日线常是不错的买点（前提是标的质地好）。今日创业板同时站上 5 日、20 日线且 MACD 红柱放大，是三者中形态最好的；科创50 三线全站上，但红柱收窄提示上攻动能边际减弱；上证最弱——5 日线未收复、红柱收窄，权重仍在拖后腿。</p>
<div class="note">MACD 用法（边氏看日线）：底背离后两次金叉=买入信号，顶背离两次死叉=卖出。当前三大指数均在金叉区、无顶背离，但上证与科创50 红柱已连续收窄，需盯是否演变成「股价新高、指标不新高」的顶部背离雏形——目前尚未出现。</div>
</div>

<div class="card">
<h2>三、分时形态</h2>
<div class="chart">{svg_sh}</div>
<div class="chart">{svg_cy}</div>
</div>

<div class="card">
<h2>四、日K · 均线 · MACD 技术图</h2>
<div class="chart">{svg_dk_sh}</div>
<div class="chart">{svg_dk_cy}</div>
</div>

<div class="card">
<h2>五、主线与轮动（边氏：能力圈内轮动，涨快放量减、找低位形态好的）</h2>
<p class="pts"><span class="tag">半导体设备 +3.05%</span><span class="tag">PCB +2.73%</span><span class="tag">CPO +2.16%</span><span class="tag">机器人 +2.33%</span> 主力净流入集中在光通信模块 <em>+72 亿</em>、CPO <em>+77 亿</em>、昨日成交前十 +40 亿——<b>前期杀跌的算力/科技主线今天全面反攻</b>，印证昨天复盘里「科技是本轮调整的锚」。</p>
<p class="pts">对应跌幅榜：旅游及景区 -3.65%、酒店餐饮 -3.82%、百货 -4.45%——<b>前几日避险的防御消费今天退潮</b>。这是一次清晰的「高低切回来」：钱从防御消费流回成长科技。按边氏轮动思路，前几天追高位防御的，正是「涨得快、放量就该减」的对象；而今天科技里形态修复、相对低位的品种更值得跟踪。</p>
<div class="note">选股三特征（边氏）：①同行业中相对低位的；②趋势票（形态走好的）；③有量化资金堆积痕迹的（涨速更快）。当前半导体设备、元件、PCB 符合「低位+形态修复+资金流入」的组合。</div>
</div>

<div class="card">
<h2>六、操作纪律（边风炜式结论）</h2>
<p class="pts">
1. <b>趋势为王，右侧确认</b>：创业板形态最强、站上关键均线，但上证未收复 5 日线、广度仅 42.2%，尚不构成全面进攻信号。程序维持 S5、午盘参考仓位 <em>20%</em>（已按早盘折扣）。<br>
2. <b>不降仓做轮动</b>：手里涨得快、放量的品种可减，换到形态好、相对低位、有资金介入的科技主线品种，在自己能力圈内做。<br>
3. <b>三个确认点</b>：午后能否守住涨幅并放量、上证能否收复 5 日线 3635、创业板红柱能否持续放大。三者兑现才谈加仓；若冲高回落且量能跟不上，按量价八法「量增价稳进头部区」处理。<br>
4. <b>不追高、不砍在最低、不抄底</b>：早盘挖坑时割肉的、现在追高的，都容易两头挨打。真正的决策点是 14:30 与收盘程序。
</p>
</div>

<div class="disc">数据来源：新浪 / 东财 / 腾讯分时交叉验证 · 日K为收盘数据 + 12-16 午盘实时点位 · 本文为技术方法演示，不构成投资建议，据此操作风险自担。</div>
</div>
</body>
</html>'''

open(OUT,'w',encoding='utf-8').write(html)
print('生成',OUT)
print('SVG数',html.count('<svg'),'外链script',html.count('<script'),'http外链',html.count('http://')+html.count('https://')-html.count('xmlns="http://www.w3.org/2000/svg"'))
