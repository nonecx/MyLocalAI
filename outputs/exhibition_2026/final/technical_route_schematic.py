from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from html import escape
import xml.etree.ElementTree as ET
import math
OUT=Path(__file__).resolve().parent
W,H,S=1600,1040,2
BG='#f2f8fb'; INK='#17374b'; MUTED='#4e6b7c'; BLUE='#307e9b'; CYAN='#3d929a'; BORDER='#b8d6e1'
im=Image.new('RGB',(W*S,H*S),BG); d=ImageDraw.Draw(im)
svg=[f'<svg xmlns="http://www.w3.org/2000/svg" width="3200" height="2080" viewBox="0 0 {W} {H}">',f'<rect width="{W}" height="{H}" fill="{BG}"/>']
font_cache={}
def font(sz,b=False):
 k=(sz,b)
 if k not in font_cache:font_cache[k]=ImageFont.truetype('C:/Windows/Fonts/msyhbd.ttc' if b else 'C:/Windows/Fonts/msyh.ttc',round(sz*S))
 return font_cache[k]
def rect(x,y,w,h,fill='#ffffff',stroke=BORDER,r=14):
 d.rounded_rectangle((int(x*S),int(y*S),int((x+w)*S),int((y+h)*S)),radius=int(r*S),fill=fill,outline=stroke,width=2)
 svg.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{fill}" stroke="{stroke}" stroke-width="1"/>')
def text(x,y,t,sz=18,b=False,color=INK):
 d.text((round(x*S),round(y*S)),t,font=font(sz,b),fill=color)
 svg.append(f'<text x="{x}" y="{y}" dominant-baseline="text-before-edge" font-family="Microsoft YaHei, Noto Sans CJK SC, sans-serif" font-size="{sz}" font-weight="{700 if b else 400}" fill="{color}">{escape(t)}</text>')
def lines(x,y,ts,sz=17,color=MUTED,gap=29):
 for i,t in enumerate(ts):text(x,y+i*gap,t,sz,color=color)
def line(points,color=BLUE,dash=False,width=2):
 pts=[(round(x*S),round(y*S)) for x,y in points]
 if dash:
  for a,b in zip(pts,pts[1:]):
   dx,dy=b[0]-a[0],b[1]-a[1]; dist=math.hypot(dx,dy)
   for start in range(0,max(1,int(dist)),16):
    end=min(start+9,dist);d.line((a[0]+dx*start/dist,a[1]+dy*start/dist,a[0]+dx*end/dist,a[1]+dy*end/dist),fill=color,width=width*S)
 else:d.line(pts,fill=color,width=width*S)
 svg.append(f'<polyline points="'+ ' '.join(f'{x},{y}' for x,y in points)+f'" fill="none" stroke="{color}" stroke-width="{width}"'+(' stroke-dasharray="8 6"' if dash else '')+'/>')
def arrow(points,color=BLUE,dash=False):
 line(points,color,dash)
 x,y=points[-1];a,b=points[-2];ang=math.atan2(y-b,x-a); p=[(x,y),(x-11*math.cos(ang-.45),y-11*math.sin(ang-.45)),(x-11*math.cos(ang+.45),y-11*math.sin(ang+.45))]
 d.polygon([(round(a*S),round(b*S)) for a,b in p],fill=color);svg.append('<polygon points="'+' '.join(f'{a:.2f},{b:.2f}' for a,b in p)+f'" fill="{color}"/>')
def box(x,y,w,h,title,body,fill='#fff',accent=BLUE,sz=17):
 rect(x,y,w,h,fill=fill);rect(x,y,6,h,fill=accent,stroke=accent,r=2);text(x+22,y+17,title,23,True);lines(x+22,y+56,body,sz)
text(60,40,'判定与生成分离',40,True)
text(424,51,'网络言论分析与谣言识别 · 技术路线',26,False,MUTED)
text(60,106,'结构化理解  →  确定性判定  →  受控解释与可追溯留痕',22,color=MUTED)
rect(60,153,1480,39,fill='#dceef4',stroke='#dceef4',r=7)
text(78,160,'核心边界：LLM 负责理解与表达；代码掌握分数和标签的最终判定权。',20,True)
text(60,213,'01  输入与编排',17,True,BLUE);text(340,213,'02  理解 / 结构化数据',17,True,BLUE);text(720,213,'03  三条独立确定性分析链',17,True,BLUE);text(1240,213,'04  结论与留痕',17,True,BLUE)
box(60,247,210,323,'输入与编排',['网络文本 / 对话','文章数、阅读量','留言量等计量','','拒绝预检 / 澄清','白名单与权限校验','历史指纹：先问再查'],fill='#ffffff',sz=16)
box(340,247,290,205,'文本 → 结构化信号',['LLM 仅做信号抽取','情绪 / 攻击性 / 逻辑','事实声明 / 话术等','经 LLM 网关访问上游'],fill='#eef6fa')
box(340,477,290,93,'计量数据直达评分',['文章数 x / 阅读量 y / 留言量 z'],fill='#edf7f7',sz=15)
box(720,247,400,89,'言论分层 · 四档',['classic：情绪 s + 攻击性 a + 逻辑 r'],fill='#ffffff',sz=16)
box(720,364,400,89,'谣言风险 · 五级',['rumor：事实声明门槛；可靠反驳证据只抬分'],fill='#ffffff',sz=15)
box(720,481,400,89,'关注度 · 闭式评分',['attention：E = f(x, y, z)，输入文章/阅读/留言量'],fill='#edf7f7',accent=CYAN,sz=15)
box(1240,247,300,323,'可审计结论',['代码输出分数与标签','缺失组件显式降级','并降低置信度','','档案 / 结论 / 证据','写入 SQLite（WAL）','面向 Web / CLI / MCP'],fill='#ffffff')
arrow([(270,350),(340,350)])
arrow([(270,524),(340,524)],CYAN)
arrow([(630,285),(720,285)])
arrow([(630,401),(720,401)])
arrow([(630,524),(720,524)],CYAN)
for yy in (291,408,525):arrow([(1120,yy),(1240,yy)])
text(660,260,'信号',13,color=MUTED);text(650,375,'信号 + 证据',12,color=MUTED)
rect(60,614,570,121,fill='#e7f3f7')
text(82,632,'条件深读：只解释，不回写判定',22,True,CYAN)
lines(82,673,['默认 E > 66 才触发；也支持 Top-K 等触发模式','深读独立缓存，不进入风险分或主分析缓存'],17,gap=28)
arrow([(920,570),(920,614)],CYAN,True)
text(938,582,'满足触发条件',14,color=CYAN)
box(720,614,400,121,'受控生成',['结构化信号 + 40 项封闭议题','LLM → JSON 解析'],fill='#edf7f7',accent=CYAN)
arrow([(1120,674),(1240,674)],CYAN,True)
box(1240,614,300,121,'代码护栏 → 解释',['证据校验 / 禁词 / 反方必填','丢弃标记降级；全失败用模板'],fill='#edf7f7',accent=CYAN,sz=15)
text(60,774,'代码展开的六步核验计划',21,True)
text(398,780,'事实取证与传播取证并行；模型不能增删步骤',16,color=MUTED)
# Six-step plan: split 2/3 and merge before 4.
rect(60,846,205,60);text(79,864,'① 抽取声明',20,True)
rect(339,816,215,50,fill='#edf7f7');text(358,830,'② 事实取证',18,True)
rect(339,887,215,50,fill='#edf7f7');text(358,901,'③ 传播取证',18,True)
rect(658,846,220,60);text(679,864,'④ 逐条评估',20,True)
rect(978,846,220,60);text(999,864,'⑤ 答案校验',20,True)
rect(1298,846,242,60);text(1323,864,'⑥ 结果落库',20,True)
line([(265,876),(303,876)]);arrow([(303,876),(303,841),(339,841)]);arrow([(303,876),(303,912),(339,912)])
line([(554,841),(602,841),(602,912),(554,912)]);arrow([(602,876),(658,876)])
arrow([(878,876),(978,876)]);arrow([(1198,876),(1298,876)])
rect(60,969,1480,34,fill='#dceef4',stroke='#dceef4',r=6)
text(77,975,'工程支撑   JSON 外置规则  ·  AST 依赖约束  ·  网关：成功缓存 / single-flight / 请求预算  ·  SQLite WAL 留痕',16,True)
text(60,1011,'依据：论文 §3.1—3.8、表1；实验上游模型：deepseek-v4.1-flash；不涉及本地模型训练/微调。',13,color=MUTED)
svg.append('</svg>')
sp=OUT/'technical_route_schematic.svg';pp=OUT/'technical_route_schematic.png'
sp.write_text('\n'.join(svg),encoding='utf-8');ET.parse(sp);im.save(pp,dpi=(200,200))
print('SVG_VALID',sp);print('PNG',pp,im.size);print('TEXT_ELEMENTS',len(ET.parse(sp).findall('.//{http://www.w3.org/2000/svg}text')))
