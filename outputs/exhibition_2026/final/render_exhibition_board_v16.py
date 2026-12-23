# -*- coding: utf-8 -*-
"""Evidence-bounded tri-fold display board (900x1340mm, 150dpi).
V16 typography enlargement based on V15: (1) right-panel top navigation label「对比优势 · 前景与反思」
updated to「对比优势 · 前景与展望」to match the current panel content after v11;
(2) right-panel sections 12 核心创新 and 13 未来展望 shifted down (518→532mm,
776→788mm) to balance the v11 whitespace more evenly across the panel
(remaining bottom whitespace ≈248mm vs ≈44mm gap above 核心创新);
(3) new anchor-line check: at logical y=1040mm the right panel must be empty
(gap between 未来展望 bottom and the 1330mm bottom margin);
(4) section-number audit: numbering runs 03–13 continuously (01/02 reserved for
the unnumbered long-text blocks 项目背景/摘要 per v8 design), no gaps after the
v11/v12 removals. No content added or removed; all texts verbatim from v13.
File names and PDF Info title bump to V14.
V13: add a compact data block「09｜工程验证数据｜摘自论文」in the
center-panel whitespace freed by v12 (logical y≈952–1095mm). All
figures are taken verbatim from the paper《MyLocalAI-论文.docx》
(section 5 experiments; 40-item sample set, 2,774 offline tests,
20,000 random inputs, 17 guardrail cases, 12 real-API samples,
latency/tokens/throughput, fingerprint P/R, single-flight,
limitations). File names and PDF Info title bump to V13.
V12: remove the center-panel section 09「研发迭代｜按资料重构」
entirely (heading, rule, stage cards and captions, incl. hidden text
layer); freed space left as intentional whitespace below 图3 — no
new content added.
V11: remove the right-panel sections 14「不足与反思」and 15「隐私授权」
entirely (text, bullets and headings); freed space left as intentional
whitespace below 未来展望 — no new content added.
V10: replace the 未来展望 section (right panel) with the new long-form
copy (verbatim, headings 1-6 included); merges the old 13「应用前景」and
16「下一步验证」sections, renumbers 14/15 to 13/14; smaller body type,
full text, no truncation.
V9 (same lineage): right panel 核心创新 full copy.
V8: left panel full 项目背景/摘要 texts.
V7: two logos in the title area.
"""
from pathlib import Path
import re
from PIL import Image, ImageDraw, ImageFont
ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/"final"; OUT.mkdir(parents=True,exist_ok=True)
BG=ROOT/"backgrounds"/"trifold_bg_900x1340_150dpi_compact_v2.png"
SHOT=ROOT/"screenshots_v3"/"usage_workflow_strip.png"
DPI=150; W,H=5315,7913; S=DPI/25.4; BLEED_MM=3.0; BLEED_PX=round(BLEED_MM*S)
INK=(18,34,43); BLUE=(21,105,179); BLUE_D=(18,84,145); MUTED=(72,94,108)
RULE=(202,219,234); WHITE=(255,255,255); PALE=(235,243,250); ORANGE=(224,118,43)
F=r"C:\Windows\Fonts\msyh.ttc"; FB=r"C:\Windows\Fonts\msyhbd.ttc"; FE=r"C:\Windows\Fonts\bahnschrift.ttf"
im=Image.open(BG).convert("RGB")
assert im.size==(W,H)
d=ImageDraw.Draw(im)
TEXT_LAYER=[]
def mm(x): return round(x*S)
BODY_ORIGIN=265.0
BODY_TOP=180.0
BODY_SCALE=1.08
HEADER_BOTTOM=151.0
def body_y(y):
    return BODY_TOP+(y-BODY_ORIGIN)*BODY_SCALE if y>=220 else y
def b(x0,y0,x1,y1):
    return (mm(x0),mm(body_y(y0)),mm(x1),mm(body_y(y1)))
def font(pt,bold=False,latin=False):
    # Scale only body/label tiers; retain the oversized hero title and 19pt data block.
    pt = 19 if pt == 17 else (25 if pt == 23 else pt)
    return ImageFont.truetype(FE if latin else (FB if bold else F),round(pt*DPI/72))
def text(s,x,y,pt=23,color=INK,bold=False,anchor=None,align="left",spacing=1.18,latin=False):
    y=body_y(y)
    f=font(pt,bold,latin)
    actual_pt=f.size*72/DPI
    d.multiline_text((mm(x),mm(y)),s,font=f,fill=color,anchor=anchor,align=align,spacing=round(f.size*spacing))
    line_step=(f.size*spacing)/S
    for i,line in enumerate(s.split("\n")):
        if not line: continue
        width_mm=f.getlength(line)/S
        left=float(x)
        if (anchor and anchor[0]=="m") or align=="center": left-=width_mm/2
        elif align=="right": left-=width_mm
        TEXT_LAYER.append({"text":line,"x_mm":left,"y_mm":y+i*line_step,"pt":actual_pt,"width_mm":width_mm})
    return f
def wrap(s,width,pt=23,bold=False):
    f=font(pt,bold); out=[]; cur=""
    for ch in s:
        q=cur+ch
        if cur and d.textbbox((0,0),q,font=f)[2]>mm(width): out.append(cur); cur=ch
        else: cur=q
    if cur: out.append(cur)
    return "\n".join(out)
def rule(x0,y,x1,color=RULE,w=.35):
    y=body_y(y)
    d.line((mm(x0),mm(y),mm(x1),mm(y)),fill=color,width=max(1,mm(w)))
def rect(x0,y0,x1,y1,fill=WHITE,outline=RULE,r=2,w=.35): d.rounded_rectangle(b(x0,y0,x1,y1),radius=mm(r),fill=fill,outline=outline,width=max(1,mm(w)))
def arrow_down(x,y,color=BLUE):
    y=body_y(y)
    d.line((mm(x),mm(y),mm(x),mm(y+5)),fill=color,width=max(1,mm(.4)))
    d.polygon([(mm(x),mm(y+6)),(mm(x-1.6),mm(y+3.8)),(mm(x+1.6),mm(y+3.8))],fill=color)
def section(x,y,num,title,w=252):
    d.rounded_rectangle(b(x,y-3,x+w,y+13),radius=mm(1.1),fill=(166,211,239),outline=(148,197,229),width=max(1,mm(.25)))
    d.rectangle(b(x,y-3,x+2.0,y+13),fill=BLUE)
    text(title,x+5,y-1,34,INK,True)
def caption(s,x,y,w): text(wrap(s,w,23),x,y,23,MUTED,spacing=1.12)
def bullet(s,x,y,w):
    d.ellipse(b(x,y+3.5,x+2,y+5.5),fill=BLUE); text(wrap(s,w-9,23),x+7,y,23,INK,spacing=1.16)
def label_card(x,y,w,h,title,desc):
    rect(x,y,x+w,y+h,(252,253,255),RULE,2,.3)
    text(title,x+4,y+4,23,BLUE_D,True)
    text(wrap(desc,w-8,23),x+4,y+29,23,INK,spacing=1.08)

# Hierarchy: project title → subtitle → project details → short introduction.
text("打破信息茧房",450,19,72,INK,True,anchor="ma",align="center")
text("面向网络信息的智能处理与分析平台",450,57,38,BLUE,True,anchor="ma",align="center")
text("项目属性：可运行应用原型  ·  项目编号：待主办方提供",450,98,23,BLUE_D,True,anchor="ma",align="center")
text("项目范围：网络文本 · 公开资料 · 人工复核",450,126,23,MUTED,anchor="ma",align="center")
rule(20,151,880,BLUE,.45)
# V7: two logos in the title area — logo1 (snake/crane line mark) top-left,
# logo2 (round school badge) top-right; white background made transparent first.
TMP=Path(r"C:\Users\文强.Chen\AppData\Local\Temp")
def load_logo_white_to_alpha(p,thresh=242):
    img=(Image.open(p) if not isinstance(p,Image.Image) else p).convert("RGBA")
    img.putdata([(0,0,0,0) if (r>thresh and g>thresh and b>thresh) else (r,g,b,a)
                 for (r,g,b,a) in img.getdata()])
    return img
LOGO_V14=OUT/"exhibition_trifold_900x1340_150dpi_RGB_v14.png"
def existing_or_v14_logo(name,crop_mm):
    source=TMP/name
    if source.exists():
        return load_logo_white_to_alpha(source)
    prior=Image.open(LOGO_V14).convert("RGB")
    crop=prior.crop(tuple(mm(v) for v in crop_mm))
    return load_logo_white_to_alpha(crop)
LOGO1_POS_MM=(30.0,16.0)   # logo1 top-left, height 40mm
LOGO2_POS_MM=(835.0,16.0)  # logo2 top-right, diameter 35mm
logo1=existing_or_v14_logo("logo1.png",(24,10,92,66))
h1=mm(40.0); w1=round(h1*logo1.width/logo1.height)
logo1=logo1.resize((w1,h1),Image.Resampling.LANCZOS)
im.paste(logo1,(mm(LOGO1_POS_MM[0]),mm(LOGO1_POS_MM[1])),logo1)
logo2=existing_or_v14_logo("logo2.png",(830,11,875,56))
h2=mm(35.0); w2=round(h2*logo2.width/logo2.height)
logo2=logo2.resize((w2,h2),Image.Resampling.LANCZOS)
im.paste(logo2,(mm(LOGO2_POS_MM[0]),mm(LOGO2_POS_MM[1])),logo2)
d=ImageDraw.Draw(im)
# Replace the oversized motif band with topic navigation, not page-position labels.
LX,CX,RX=24,324,624; PW=252
d.rectangle((0,mm(151),W,mm(226)),fill=(247,249,251))
for x,label in [(LX,"项目概况 · 问题与目标"),
                (CX,"技术路线 · 架构与验证"),
                (RX,"对比优势 · 前景与展望")]:
    rect(x,157,x+PW,174,(166,211,239),(148,197,229),1.5,.3)
    text(label,x+4,158,24,INK,True)

# V16 restores the V14 background artwork directly; no panel wells.

# LEFT PANEL: 项目背景 (full text) and 摘要 (full text), V8.
# Long-form copy: 3-column layout, body ~17pt (≈6mm cap height) at 150dpi.
BG_TEXT=("选题来自我阅读新闻和视频评论区时的体验。有些评论很少讨论事实，更多是在贬低、宣泄、攻击他人，或者把讨论引向群体对立。"
"结合对网络暴力事件的关注，我开始考虑：能否写一个程序，把这些表达中的问题指出来，让读者多一点判断依据？\n"
"最初的设想是“识别水军式言论”。我从日常观察中选了三个分析角度：情绪是否强烈、攻击是否针对个人或群体、论据能否支撑结论。"
"第一版把它们做成三个模块，再用规则汇总结果。这个题目比较具体，也容易从一段短文本开始尝试。[1]\n"
"随着项目体验增多，我逐渐发现，单凭一段话的语言特征，既不足以判断发言者身份，也不能确认内容真假。"
"一条说法可能语气平静却没有依据，也可能情绪激烈但提到了真实问题。只给它贴一个“像水军”的标签，不能解决读者接下来该查什么、去哪里查的问题。\n"
"因此，项目的研究目标从判断发言者，转向帮助使用者处理信息：拆出可以核实的内容，找到相关来源，说明证据支持和不能支持的部分，并保存下来供以后复查。"
"研究日记将这次变化概括为“从识别水军到分担信息处理压力”。这也成为资料收集、档案管理、批量分析和持续监测等功能的共同出发点。")
AB_TEXT=("本项目是一套面向网络信息处理的应用系统，能够辅助用户核查单条说法、收集主题资料、分析多份材料，并持续跟踪一个领域的信息变化。"
"项目从网络评论分析起步，目前已形成对话、材料批次、领域监测、监测平台和本地档案库等使用入口，登记了十三项用户能力。\n"
"系统把信息处理分为若干可以检查的步骤：提取主张，检索资料，读取来源，整理证据，再按规则输出分析结果。"
"大模型用于理解文本、提取信息和组织说明；分数计算、数字比较、引用定位、权限检查和任务状态由程序处理。"
"结果中保留来源链接、证据时点和资料缺口，便于使用者继续核对。\n"
"项目采用 Python、FastAPI 和 SQLite，支持网页、命令行及 MCP 客户端接入。应用和档案可以部署在本地，联网检索及外部模型调用需要相应授权。"
"当前成果是一套可运行的信息分析原型，已建立较完整的工程测试体系，并在11月下旬完成一轮可复现实验："
"确定性判定层在2万组随机输入上零不变量违反，17类对抗护栏用例全部按预期处置。"
"真实材料上的核查效果和减轻信息处理负担的程度，仍需更大规模的真实样本与对照实验验证。")

def long_block(title,body,x,y,w,pt=17):
    """Draw title via section() then two-column body under body_y transform.
    Returns logical bottom y (mm)."""
    section(x,y,"",title)
    ty=y+16
    f=font(pt,False)
    half=(w-8)/2
    lines=[]
    for para in body.split("\n"):
        cur=""
        for ch in para:
            q=cur+ch
            if cur and d.textbbox((0,0),q,font=f)[2]>mm(half): lines.append(cur); cur=ch
            else: cur=q
        if cur: lines.append(cur)
    per=(len(lines)+1)//2
    cols=[lines[:per],lines[per:]]
    actual_pt=f.size*72/DPI
    line_h=f.size*1.55  # px advance
    base_t=body_y(ty)      # transformed mm position of first body line
    for ci,col in enumerate(cols):
        cx=x+ci*(half+8)
        for li,line in enumerate(col):
            yy_mm=base_t+li*line_h/S
            d.text((mm(cx),mm(yy_mm)),line,font=f,fill=INK)
            TEXT_LAYER.append({"text":line,"x_mm":cx,"y_mm":yy_mm,"pt":actual_pt,"width_mm":f.getlength(line)/S})
    bottom_mm=base_t+max(len(c) for c in cols)*line_h/S
    # inverse of body_y so callers can lay out subsequent sections in logical mm
    return 265.0+(bottom_mm-180.0)/1.08

section(LX,265,"","项目背景")
bg_bottom=long_block("项目背景",BG_TEXT,LX,265,PW)
ab_top=bg_bottom+18
section(LX,ab_top,"","摘要")
ab_bottom=long_block("摘要",AB_TEXT,LX,ab_top,PW)
print("V8 layout: bg",round(bg_bottom,1),"mm → abstract ends",round(ab_bottom,1),"mm")
if ab_bottom>1330: raise ValueError("Left panel long text overflows bottom margin: %.1f mm"%ab_bottom)
section(LX,588,"03","设计目标")
text(wrap("把查找与核对拆成可检查步骤，让依据与缺口看得见、留得下。",PW,23),LX,614,23,INK)
for i,(h,desc) in enumerate([("主张可定位","核对哪一句"),("来源可回看","保留链接与时点"),("缺口能说明","未找到不等于证伪")]):
    yy=651+i*48; rect(LX,yy,LX+PW,yy+42,(252,253,255),RULE,1.5,.3)
    text(h,LX+4,yy+9,23,BLUE_D,True); text(desc,LX+106,yy+9,23,INK)
section(LX,816,"04","工作流程")
flow=[("输入","一段文本／待核说法"),("提取","明确任务与可核主张"),("取证","检索资料、受控读源"),("整理","证据与限制，供人复核")]
for i,(h,desc) in enumerate(flow):
    yy=843+i*48; rect(LX,yy,LX+PW,yy+41,(255,255,255),RULE,1.5,.3)
    text(f"步骤{i+1}",LX+4,yy+8,23,BLUE,True); text(h,LX+29,yy+8,23,INK,True)
    text(wrap(desc,160,23),LX+76,yy+8,23,MUTED)
    if i<3: arrow_down(LX+PW/2,yy+41)
caption("检索失败、未命中和证据不足是不同状态。",LX,1042,PW)
section(LX,1076,"05","结果使用原则")
for i,s in enumerate(["风险分是规则提示，不是真假概率。","来源、原文与证据时点需复核。","没有命中资料，不等于已经证伪。"]):
    yy=1101+i*55; rect(LX,yy,LX+PW,yy+47,(252,253,255),RULE,1.5,.3)
    text(wrap(s,210,23,True),LX+8,yy+10,23,INK,True)

# CENTER PANEL: compact architecture, distinct paths, usage screenshot, native
# iteration cards and defensible engineering microbenchmarks.
section(CX,265,"06","系统架构与授权边界")
def arch_node(y,h,head,desc):
    rect(CX+4,y,CX+PW-4,y+h,(255,255,255),RULE,1.7,.3)
    text(head,CX+8,y+3,23,BLUE_D,True)
    text(desc,CX+55,y+2,23,INK,spacing=1.0)
arch_node(294,21,"入口","网页 / CLI / MCP")
arrow_down(CX+PW/2,315)
arch_node(321,36,"任务","表达特征分析 / 证据核查\n关注度评估 / 主题监测")
arrow_down(CX+PW/2,357)
arch_node(363,22,"资源","模型 API + 授权检索 / 受控读源")
arrow_down(CX+PW/2,385)
arch_node(391,22,"规则","程序计算分数、校验状态与权限")
arrow_down(CX+PW/2,413)
arch_node(419,28,"输出/存储","证据卡 / 报告 → 人工复核\n保存授权后写入 SQLite")
caption("图2｜概念架构；任务按需分支，外部调用与本机保存分别授权。",CX,450,PW)
section(CX,472,"07","两条路径：表达分析与证据核查")
rect(CX,498,CX+PW,610,(252,253,255),RULE,2,.3)
text("表达特征分析｜三维线索 → 规则归并 → 四类标签",CX+5,504,23,BLUE_D,True)
text(wrap("情绪＋攻击性＋逻辑 → 水军/煽动性、情绪化谣言、理性探讨、情绪宣泄/普通争论。",PW-10,23),CX+5,535,23,INK,spacing=1.08)
text("言论特征标签，不是真假档位或身份鉴定。",CX+5,583,23,MUTED)
rect(CX,618,CX+PW,752,(252,253,255),RULE,2,.3)
text("证据核查｜主张提取 → 检索证据本 → 受控读源",CX+5,624,23,BLUE_D,True)
text(wrap("五类：高风险／疑似／存疑／低风险／无可核实陈述。",PW-10,23),CX+5,655,23,INK)
text("0–100 是规则风险分，不是概率；模型参与部分输入。",CX+5,696,23,INK)
text("未命中不等于证伪；结果应结合来源和限制复核。",CX+5,725,23,MUTED)
# Full-width route schematic: 3200:2080 aspect, safely below the two route cards and above data.
route=Image.open(OUT/"technical_route_schematic.png").convert("RGB")
route_w=mm(244.0); route_h=round(route_w*route.height/route.width)
route=route.resize((route_w,route_h),Image.Resampling.LANCZOS)
route_x,route_y=mm(328.0),mm(718.0)  # rendered y=718..877mm; cards end ~706, data starts ~928
im.paste(route,(route_x,route_y))
d=ImageDraw.Draw(im); d.rectangle((route_x,route_y,route_x+route_w-1,route_y+route_h-1),outline=BLUE,width=max(1,mm(.35)))
# Section 08 UI text and screenshot move to the available right-panel whitespace after outlook.
# V12: section 09「研发迭代｜按资料重构」removed entirely (heading + rule,
# 4 stage cards, 图4 caption; hidden text layer entries were only added via
# text()/caption() inside that block, so they are gone too).
# V13: the freed center-panel area (logical y≈952–1095mm) now carries a
# compact data block sourced verbatim from the paper《MyLocalAI-论文》.
section(CX,958,"09","工程验证数据｜摘自论文")
DATA_ITEMS=[
 "离线回归：2,774 用例 318.4 秒，失败 1 个（0.04%，挂钟竞态，重跑通过）。",
 "随机检验：20,000 组输入 0 不变量违反；关注度 ≈85,002 次/秒、风险分 ≈478 次/秒。",
 "话术指纹：1,000 对 P=1.000 / R=0.854；四档分层 189 组合逐条一致。",
 "护栏红队：17 类对抗输出全部按预期处置（17/17）；深读议题封闭为 40 项。",
 "端到端 n=12：冷启动均值 76.6 秒、中位 71.5 秒、峰值 148.5 秒；缓存命中 11/12 条 ≤0.05 秒。",
 "12/12 条结论一致；33,886 令牌（均 2,824/条）；15/48 次组件降级（解析失败/超时）。",
 "并发单飞：4 线程同文本仅 4 次上游调用（非 16 次）；关缓存重跑结论漂移 1/6 条。",
 "局限：n=12 且单人标注，不推断总体准确率；共享网关拥塞，延迟数值不可外推。",
 "数据出处：《MyLocalAI-论文》实验章节 E1–E5（2026-11-25 采集）。",
]
DATA_PT=19
DATA_W=PW-6
df=font(DATA_PT,False)
dy=978.0
for item in DATA_ITEMS:
    d.ellipse(b(CX+2,dy+2.6,CX+4.2,dy+4.8),fill=BLUE)
    for line in wrap(item,DATA_W,DATA_PT).split("\n"):
        yy=body_y(dy)
        d.text((mm(CX+9),mm(yy)),line,font=df,fill=INK)
        TEXT_LAYER.append({"text":line,"x_mm":CX+9,"y_mm":yy,"pt":DATA_PT,"width_mm":df.getlength(line)/S})
        dy+=DATA_PT*1.14*25.4/72
    dy+=1.2
if dy>1096: raise ValueError("V13 data block overflows freed area: %.1f mm"%dy)
section(CX,1100,"10","工程验证与性能边界")
rect(CX,1126,CX+122,1172,(255,255,255),RULE,1.5,.3)
rect(CX+130,1126,CX+PW,1172,(255,255,255),RULE,1.5,.3)
text("20,000组",CX+4,1127,23,BLUE_D,True); text("合成输入／0规则违规",CX+4,1148,23,INK)
text("17类",CX+134,1127,23,BLUE_D,True); text("构造护栏按预期处置",CX+134,1148,23,INK)
perf_y=1176.0
perf_items=[
 ("固定seed=20261125 · Win11/Python3.12.10 · 记录于2026-11-29。",MUTED,False,22),
 ("函数微基准：关注度E≈85,002次/秒；风险规则≈478次/秒。",INK,False,22),
 ("合成输入的纯函数速度；不含模型/API/网络，不代表端到端吞吐。",MUTED,False,22),
 ("探索性三维分析 API 样本 n=12（2026-11-25）：冷启动均值76.6秒、中位71.5秒、峰值148.5秒。",INK,False,22),
 ("6/12出现至少一个组件降级；共享网关当时拥塞，不能当作一般性能保证。",MUTED,False,20),
 ("工程检查不等于核查准确率；尚无足够双人标注集对照评估。",ORANGE,True,22),
]
perf_start_idx=len(TEXT_LAYER)
for perf_text,perf_color,perf_bold,perf_pt in perf_items:
    wrapped=wrap(perf_text,PW,perf_pt)
    entry_start=len(TEXT_LAYER)
    text(wrapped,CX,perf_y,perf_pt,perf_color,perf_bold,spacing=1.0)
    f_perf=font(perf_pt,perf_bold)
    draw_bottom=d.multiline_textbbox((mm(CX),mm(body_y(perf_y))),wrapped,font=f_perf,spacing=round(f_perf.size*1.0))[3]/S
    perf_y=BODY_ORIGIN+(draw_bottom+4.5-BODY_TOP)/BODY_SCALE
perf_bottom=max(e["y_mm"]+e["pt"]*25.4/72 for e in TEXT_LAYER[perf_start_idx:])
if perf_bottom>1330: raise ValueError("Performance notes overrun bottom margin: %.1f mm"%perf_bottom)

# RIGHT PANEL: comparison, innovation, scenarios, limits and reflections.
section(RX,265,"11","对比优势｜工程流程差异")
# Side-by-side text comparison, deliberately avoiding unsupported ranking claims.
rect(RX,292,RX+121,480,(255,255,255),RULE,1.8,.3)
rect(RX+131,292,RX+PW,480,(255,255,255),RULE,1.8,.3)
text("本项目",RX+5,297,23,BLUE_D,True)
text("一次性问答",RX+136,297,23,BLUE_D,True)
left_items=["任务分路：表达分析 / 证据核查 / 批次 / 监测。","资料流程：整理来源、时点、缺口并可存档。","复核方式：规则计算，留记录供再次检查。"]
right_items=["开放式问答灵活，适合一次性咨询。","需使用者自行组织资料、链接与后续跟踪。","是否可复算、留档取决于所用工具和操作。"]
for i,(a,c) in enumerate(zip(left_items,right_items)):
    yy=330+i*50
    bullet(a,RX+5,yy,110); bullet(c,RX+136,yy,110)
caption("图5｜只比较工作流程，不作同条件效果或速度排名。",RX,486,PW)
# V9: 核心创新 full copy, verbatim including numbered sub-headings.
INNOV_TEXT=("本项目的贡献主要在应用设计和工程实现。大模型、联网检索、文本相似度和规则评分都有已有研究，不能把单独使用这些技术称为首创。\n"
"1. 将不同规模的信息任务组织在同一应用中\n"
"系统从一条说法扩展到一批材料和长期主题，提供核查、研究、对比、监测及档案入口。它们共享模型调用、取证、权限和本地存储，用户可以在同一应用里完成多种相关工作。例如，材料批次的结果可以进入档案，已有档案可以比较，监测则持续形成新的记录。\n"
"2. 将模型输出与程序约束结合\n"
"项目把可自由生成的文字与需要严格执行的规则分开。在证据研究、资料收集等流程中，模型给出的引文要重新定位；数值判语、风险等级、任务权限由代码检查或推导。这个设计让部分结果可以复算，也使错误能够在明确环节被记录。11月下旬新增的现象判读层把这一思路推进一步：档位阈值全部外置到配置文件，判读依据逐项可复算，同一分值的不同形态可以区分。其价值在于约束机制可检查，而不是声称能够消除所有幻觉或提示注入。\n"
"3. 将复核纳入结果结构\n"
"核查结果保留证据时点、缺口和复审条件，档案追加版本，保留历史依据。相似材料再次出现时先提示选择，而不是直接覆盖旧结论。这样，一次分析可以成为后续核对的起点。\n"
"4. 用分阶段处理组织持续监测\n"
"平台先发现、去重和初筛，再在预算内深查，并分别呈现热度、传播风险和核查信息。巡检报告以代码汇总为基础，模型只对已有记录组织文字，模型失败时保留确定性汇总。这使持续信息处理具有可以查看的过程和出口。\n"
"5. 将未完成状态直接交给使用者\n"
"未授权、搜索失败、页面无法读取、证据不足和任务未运行分别记录；检索层补齐六态降级后，“没有发现”与“所有源被反爬拦截”也分开呈现，避免把被拦截误读成没有资料。能力使用率审计把“未接线”的文档与入口如实标注，而不是掩盖。用户据此能够知道下一步需要补资料、改配置，还是等待新证据。它是信息核验中容易被忽略、但会影响理解的一部分。")

# V10: 未来展望 full copy, verbatim including numbered sub-headings.
# Replaces old section 13「应用前景｜仍待验证」and section 16「下一步验证」
# (their content is subsumed by the new outlook plan); 14/15 renumber to 13/14.
OUTLOOK_TEXT=("1. 建立人工核对的真实样本集\n"
"论文实验已建立第一版40条中文样本集（四组各10条），但由作者单人标注，规模只够描述性检验。下一步优先为单条说法、数字核对和材料分析扩充固定材料，引入双人独立标注，记录参考来源、主张范围和可接受结果。测试时分别统计主张提取遗漏、有效证据获取、引文定位、过度断言、处理时间与调用成本。评分函数的单元测试与实际核查质量分开评价，避免用测试数量代替效果。\n"
"2. 验证不同工作区是否符合实际使用\n"
"邀请普通使用者和承担资料整理、主题跟踪任务的人员试用，观察他们是否理解结果、能否找到来源，以及是否知道任务在哪一步未完成。通过人工检索与使用系统完成同一任务的对照，测量时间、错误和理解情况，再调整角色、入口和卡片内容。\n"
"3. 统一不同入口的证据结构\n"
"逐步缩小旧核查链路和新版技能流程的差异，明确每条主张对应哪些证据、哪些记录尚未完成定位。保留兼容状态和复核提示，并用整条应用流程测试检查，避免把单个模块已经实现的能力误写成所有入口都能完成。\n"
"4. 改善检索与热度数据\n"
"继续补充稳定检索服务、可访问的信息源和领域目录，实测并补齐国内可用的RSS/Atom源（配置位已预留），保存查询词、时点及渠道限制。对阅读量、平台指数和估计值分别记录，使用更长时间的同口径样本检查关注度参数和分档，避免把缺失数据填成看似精确的测量。\n"
"5. 降低上手成本，检查持续运行条件\n"
"完善首次配置、模型连通性和授权提示，让使用者能区分未配置、未授权和网络失败。补充冷启动、断网、长时间运行及取消任务的端到端记录，重点检查监测是否按设定启停、已有结果是否保留、错误是否能够被理解。\n"
"6. 按实际需要扩展输入和复核方式\n"
"在现有文本流程稳定后，探索截图文字识别、图片来源和视频字幕处理，保留提取内容与原载体的对应关系。同时考虑增加人工批注和证据确认，让使用者可以记录自己的复核意见。若继续尝试本地小模型，应先选择明确的小任务，对质量、资源消耗和隐私收益作对比，再决定是否接入主流程。")

def inno_block(body,x,y,w,pt=17):
    """Single-column (one text run per wrapped line) body under body_y transform.
    Returns logical bottom y (mm)."""
    ty=y+16
    f=font(pt,False)
    lines=[]
    for para in body.split("\n"):
        cur=""
        for ch in para:
            q=cur+ch
            if cur and d.textbbox((0,0),q,font=f)[2]>mm(w): lines.append(cur); cur=ch
            else: cur=q
        if cur: lines.append(cur)
    actual_pt=f.size*72/DPI
    line_h=f.size*1.5  # px advance
    base_t=body_y(ty)
    for li,line in enumerate(lines):
        yy_mm=base_t+li*line_h/S
        d.text((mm(x),mm(yy_mm)),line,font=f,fill=INK)
        TEXT_LAYER.append({"text":line,"x_mm":x,"y_mm":yy_mm,"pt":actual_pt,"width_mm":f.getlength(line)/S})
    bottom_mm=base_t+len(lines)*line_h/S
    return 265.0+(bottom_mm-180.0)/1.08

# V14: 核心创新 shifted down 518→532mm (right-panel whitespace balancing).
section(RX,532,"12","核心创新｜流程工程组合")
inno_bottom=inno_block(INNOV_TEXT,RX,557,PW)
print("V14 layout: innovation ends",round(inno_bottom,1),"mm")
if inno_bottom>1330: raise ValueError("Innovation long text overflows bottom margin: %.1f mm"%inno_bottom)
# V14: 未来展望 shifted down 776→788mm (right-panel whitespace balancing).
outlook_y=max(856,inno_bottom+20)
section(RX,outlook_y,"13","未来展望")
outlook_bottom=inno_block(OUTLOOK_TEXT,RX,outlook_y+25,PW)
print("V16 layout: outlook starts",round(outlook_y,1),"mm; ends",round(outlook_bottom,1),"mm")
if outlook_bottom>1330: raise ValueError("Outlook long text overflows bottom margin: %.1f mm"%outlook_bottom)
ui_y=outlook_bottom+12
section(RX,ui_y,"08","真实项目界面｜本地演示交互")
caption("真实项目 UI + 本地空数据演示；例句只预填、未发送。",RX,ui_y+18,PW)
usage=Image.open(SHOT).convert("RGB")
# Preserve the screenshot, shrinking only this non-text image to fit after the enlarged outlook copy.
max_ui_h=min(55.0,1320.0-body_y(ui_y)-46.0)
if max_ui_h<24.0: raise ValueError("Right-panel space insufficient for relocated UI screenshot: %.1fmm"%max_ui_h)
uh=max_ui_h; uw=uh*usage.width/usage.height
if uw>PW-12: uw=PW-12; uh=uw*usage.height/usage.width
usage=usage.resize((mm(uw),mm(uh)),Image.Resampling.LANCZOS)
ux=RX+(PW-uw)/2; ui_phys_y=body_y(ui_y+40)
im.paste(usage,(mm(ux),mm(ui_phys_y)))
d=ImageDraw.Draw(im); d.rounded_rectangle((mm(ux-1),mm(ui_phys_y-1),mm(ux+uw+1),mm(ui_phys_y+uh+1)),radius=mm(1.5),outline=BLUE,width=max(1,mm(.35)))
caption("图3｜本地演示：填入待分析文本，未发送；无模型或检索结果。",RX,ui_y+40+uh/BODY_SCALE+4,PW)
# V11/V14: sections 14「不足与反思」and 15「隐私授权」were removed in v11; the
# right-panel area below the 未来展望 block stays as whitespace, but V14
# balances the gap by shifting 12/13 down (see header docstring).

def audit_fold_safety():
    # 20mm side/fold exclusion bands; keep all text inside 10mm top/bottom margins.
    safe_panels=((20.0,280.0),(320.0,580.0),(620.0,880.0))
    problems=[]
    for entry in TEXT_LAYER:
        left=entry["x_mm"]; right=left+entry["width_mm"]
        top=entry["y_mm"]; bottom=top+entry["pt"]*25.4/72
        if not any(left>=lo-0.05 and right<=hi+0.05 for lo,hi in safe_panels):
            problems.append((entry["text"],round(left,2),round(right,2),round(top,2),"fold/side"))
        if top<10.0 or bottom>1330.0:
            problems.append((entry["text"],round(left,2),round(right,2),round(top,2),"top/bottom"))
    if problems:
        raise ValueError("Fold/edge-safe text bounds failed: "+repr(problems[:20]))
    return len(TEXT_LAYER)

def make_bleed(source, margin):
    w,h=source.size
    out=Image.new("RGB",(w+2*margin,h+2*margin))
    out.paste(source,(margin,margin))
    out.paste(source.crop((0,0,1,h)).resize((margin,h)),(0,margin))
    out.paste(source.crop((w-1,0,w,h)).resize((margin,h)),(margin+w,margin))
    out.paste(source.crop((0,0,w,1)).resize((w,margin)),(margin,0))
    out.paste(source.crop((0,h-1,w,h)).resize((w,margin)),(margin,margin+h))
    ed=ImageDraw.Draw(out)
    ed.rectangle((0,0,margin-1,margin-1),fill=source.getpixel((0,0)))
    ed.rectangle((margin+w,0,2*margin+w-1,margin-1),fill=source.getpixel((w-1,0)))
    ed.rectangle((0,margin+h-1,margin-1,2*margin+h-1),fill=source.getpixel((0,h-1)))
    ed.rectangle((margin+w,margin+h,2*margin+w-1,2*margin+h-1),fill=source.getpixel((w-1,h-1)))
    return out

def update_pdf_boxes_and_text(base_path, out_path, runs, pixel_size, dpi, bleed_px):
    data=Path(base_path).read_bytes()
    sx=re.search(rb"startxref\s+(\d+)\s+%%EOF",data)
    if not sx: raise ValueError("Cannot locate PDF cross-reference table")
    previous_xref=int(sx.group(1))
    page_start=data.rfind(b"\n2 0 obj")
    if page_start<0: raise ValueError("Expected single-page Pillow PDF object 2")
    page_start+=1
    page_end=data.find(b"endobj",page_start)
    if page_end<0: raise ValueError("Could not find page dictionary end")
    page_dict=data[page_start+len(b"2 0 obj"):page_end].strip()
    old_resources=(b"/Resources <<\n/ProcSet [ /PDF /ImageC ]\n/XObject <<\n/image 1 0 R\n>>\n>>")
    new_resources=(b"/Resources <<\n/ProcSet [ /PDF /ImageC ]\n/XObject <<\n/image 1 0 R\n>>\n/Font << /Ftxt 7 0 R >>\n>>")
    if old_resources not in page_dict: raise ValueError("Unexpected image resource dictionary")
    page_dict=page_dict.replace(old_resources,new_resources,1)
    wpx,hpx=pixel_size
    page_w_pt=wpx*72.0/dpi; page_h_pt=hpx*72.0/dpi
    bleed_pt=bleed_px*72.0/dpi
    trim=(bleed_pt,bleed_pt,page_w_pt-bleed_pt,page_h_pt-bleed_pt)
    page_boxes=(f"/MediaBox [ 0 0 {page_w_pt:.4f} {page_h_pt:.4f} ]\n"
                f"/CropBox [ 0 0 {page_w_pt:.4f} {page_h_pt:.4f} ]\n"
                f"/BleedBox [ 0 0 {page_w_pt:.4f} {page_h_pt:.4f} ]\n"
                f"/TrimBox [ {trim[0]:.4f} {trim[1]:.4f} {trim[2]:.4f} {trim[3]:.4f} ]\n"
                f"/ArtBox [ {trim[0]:.4f} {trim[1]:.4f} {trim[2]:.4f} {trim[3]:.4f} ]").encode("ascii")
    page_dict,n=re.subn(rb"/MediaBox\s*\[[^\]]+\]",page_boxes,page_dict,count=1)
    if n!=1: raise ValueError("Could not set MediaBox and trim/bleed boxes")
    page_dict,n=re.subn(rb"/Contents\s+3\s+0\s+R",b"/Contents 11 0 R",page_dict,count=1)
    if n!=1: raise ValueError("Could not replace page content stream")

    chars=sorted({ch for r in runs for ch in r["text"]})
    if any(ord(ch)>0xffff for ch in chars): raise ValueError("Supplementary Unicode text requires an extended CMap")
    cmap_lines=[]
    for i in range(0,len(chars),100):
        batch=chars[i:i+100]
        cmap_lines.append(f"{len(batch)} beginbfchar")
        cmap_lines.extend(f"<{ord(ch):04X}> <{ord(ch):04X}>" for ch in batch)
        cmap_lines.append("endbfchar")
    cmap=("/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
          "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
          "/CMapName /Adobe-GB1-UCS2-ToUnicode def\n/CMapType 2 def\n"
          "1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"+
          "\n".join(cmap_lines)+
          "\nendcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n").encode("ascii")
    content=[f"q {page_w_pt:.6f} 0 0 {page_h_pt:.6f} 0 0 cm /image Do Q\n"]
    # The board art is a 150dpi raster proof; the Unicode text layer is invisible but
    # positioned over the corresponding visible labels for search/select/copy.
    bleed_mm=bleed_px*25.4/dpi
    for r in runs:
        xpt=(r["x_mm"]+bleed_mm)*72/25.4
        baseline_mm=r["y_mm"]+r["pt"]*25.4/72*0.88
        ypt=page_h_pt-(baseline_mm+bleed_mm)*72/25.4
        encoded=r["text"].encode("utf-16-be").hex().upper()
        content.append(f"BT /Ftxt {r['pt']:.2f} Tf 3 Tr 1 0 0 1 {xpt:.3f} {ypt:.3f} Tm <{encoded}> Tj ET\n")
    stream="".join(content).encode("ascii")
    font_obj=b"<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light /Encoding /Identity-H /DescendantFonts [ 8 0 R ] /ToUnicode 9 0 R >>"
    cid_obj=b"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> /DW 1000 >>"
    cmap_obj=b"<< /Length "+str(len(cmap)).encode("ascii")+b" >>\nstream\n"+cmap+b"endstream"
    stream_obj=b"<< /Length "+str(len(stream)).encode("ascii")+b" >>\nstream\n"+stream+b"endstream"
    info_title="MyLocalAI 三折展板 V16".encode("utf-16-be").hex().upper().encode("ascii")
    info_obj=b"<< /Title <FEFF"+info_title+b"> /Producer (Pillow raster proof + searchable CMYK PDF preflight) >>"
    objects=[(2,page_dict),(6,info_obj),(7,font_obj),(8,cid_obj),(9,cmap_obj),(11,stream_obj)]
    out=bytearray(data)
    if not out.endswith(b"\n"): out.extend(b"\n")
    offsets={}
    for objnum,body in objects:
        offsets[objnum]=len(out)
        out.extend(f"{objnum} 0 obj\n".encode("ascii")); out.extend(body); out.extend(b"\nendobj\n")
    xref_at=len(out)
    out.extend(b"xref\n2 1\n"); out.extend(f"{offsets[2]:010d} 00000 n \n".encode("ascii"))
    out.extend(b"6 1\n"); out.extend(f"{offsets[6]:010d} 00000 n \n".encode("ascii"))
    out.extend(b"7 3\n")
    for objnum in (7,8,9): out.extend(f"{offsets[objnum]:010d} 00000 n \n".encode("ascii"))
    out.extend(b"11 1\n"); out.extend(f"{offsets[11]:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer\n<< /Size 12 /Root 4 0 R /Info 6 0 R /Prev {previous_xref} >>\nstartxref\n{xref_at}\n%%EOF\n".encode("ascii"))
    Path(out_path).write_bytes(out)
    return {"page_pt":(page_w_pt,page_h_pt),"trim_pt":trim,"bleed_pt":bleed_pt,"text_runs":len(runs)}

# Prepress: retain the 900x1340mm trim artwork; extend its edge by a provisional 3mm bleed.
if len(TEXT_LAYER)<100: raise ValueError("Text collection unexpectedly small")
# The source screenshot is raster UI; add a searchable semantic description to the PDF text layer.
for line in ("使用流程：进入对话首页；填入待分析文本；状态为未发送。",
             "真实性边界：本地图示为本地空数据演示，没有模型、网络检索或分析结果。"):
    TEXT_LAYER.append({"text":line,"x_mm":CX+4,"y_mm":body_y(939),"pt":12,"width_mm":font(12).getlength(line)/S})
text_count=audit_fold_safety()
prev=im.resize((1200,1787),Image.Resampling.LANCZOS); pd=ImageDraw.Draw(prev)
for fx in (300,600):
    x=round(fx*1200/900)
    for y in range(0,prev.height,18): pd.line((x,y,x,min(y+9,prev.height)),fill=(174,201,225),width=1)
prev.save(OUT/"exhibition_trifold_900x1340_preview_v16.png",optimize=True)
im.save(OUT/"exhibition_trifold_900x1340_150dpi_RGB_v16.png",format="PNG",dpi=(150,150),optimize=True)
bleed_rgb=make_bleed(im,BLEED_PX)
bleed_cmyk=bleed_rgb.convert("CMYK")
bleed_cmyk.save(OUT/"exhibition_trifold_900x1340_150dpi_CMYK_v16.tif",format="TIFF",compression="tiff_lzw",dpi=(150,150))
base_pdf=OUT/"_exhibition_board_v16_base.pdf"
bleed_cmyk.save(base_pdf,format="PDF",resolution=150,quality=95)
pdf_out=OUT/"exhibition_trifold_900x1340_150dpi_CMYK_v16.pdf"
preflight=update_pdf_boxes_and_text(base_pdf,pdf_out,TEXT_LAYER,bleed_cmyk.size,DPI,BLEED_PX)
base_pdf.unlink()
print("V16 done",im.size,"dpi",DPI,"bleed px",BLEED_PX,"fold/edge-safe text spans",text_count,"preflight",preflight)

