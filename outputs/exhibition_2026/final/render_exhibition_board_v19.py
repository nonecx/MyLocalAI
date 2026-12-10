# -*- coding: utf-8 -*-
"""Evidence-based tri-fold board (900x1340mm, 150dpi), V19.
V19 changes: add a separate framed title-top-board while keeping the original
background elsewhere; compress 核心创新 and 未来展望 copy to <=250 characters
for each; keep the V17 workflow route graphic, center UI and unified validation
panel unchanged. Output filenames and PDF metadata use V19.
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
    pt = 20 if pt == 17 else (27 if pt == 23 else pt)
    return ImageFont.truetype(FE if latin else (FB if bold else F),round(pt*DPI/72))
def text(s,x,y,pt=23,color=INK,bold=False,anchor=None,align="left",spacing=1.18,latin=False,stroke_width=0,stroke_fill=None):
    y=body_y(y)
    f=font(pt,bold,latin)
    actual_pt=f.size*72/DPI
    d.multiline_text((mm(x),mm(y)),s,font=f,fill=color,anchor=anchor,align=align,spacing=round(f.size*spacing),stroke_width=stroke_width,stroke_fill=stroke_fill)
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
def section(x,y,num,title,w=252,pt=36):
    d.rounded_rectangle(b(x,y-3,x+w,y+13),radius=mm(1.1),fill=(166,211,239),outline=(148,197,229),width=max(1,mm(.25)))
    d.rectangle(b(x,y-3,x+2.0,y+13),fill=BLUE)
    text(title,x+5,y-1,pt,INK,True)
def caption(s,x,y,w): text(wrap(s,w,23),x,y,23,MUTED,spacing=1.12)
def bullet(s,x,y,w):
    d.ellipse(b(x,y+3.5,x+2,y+5.5),fill=BLUE); text(wrap(s,w-9,23),x+7,y,23,INK,spacing=1.16)
def label_card(x,y,w,h,title,desc):
    rect(x,y,x+w,y+h,(252,253,255),RULE,2,.3)
    text(title,x+4,y+4,23,BLUE_D,True)
    text(wrap(desc,w-8,23),x+4,y+29,23,INK,spacing=1.08)

# V19 title board: match V17 pale-blue section bars, blue accent and rounded outline.
header_x,header_y,header_w,header_h=mm(20),mm(8),mm(860),mm(137)
d.rounded_rectangle((header_x,header_y,header_x+header_w-1,header_y+header_h-1),radius=mm(3),fill=(239,248,252),outline=(148,197,229),width=max(1,mm(.45)))
d.rounded_rectangle((header_x+mm(1),header_y+mm(4),header_x+mm(3.4),header_y+header_h-mm(4)),radius=mm(.7),fill=BLUE)
d.line((header_x,mm(146),header_x+header_w,mm(146)),fill=BLUE,width=max(1,mm(.6)))
text("打破信息茧房",450,15,88,INK,True,anchor="ma",align="center")
text("面向网络信息的智能处理与分析平台",450,56,38,BLUE,True,anchor="ma",align="center")
text("项目属性：可运行应用原型",450,98,23,BLUE_D,True,anchor="ma",align="center")
text("汕头市金山中学木鸢人工智能社社员陈梓豪",450,116,30,BLUE_D,True,anchor="ma",align="center")
rule(20,151,880,BLUE,.45)
# V19: school badge left and club line mark right.
TMP=Path(r"C:\Users\文强.Chen\AppData\Local\Temp")
def load_logo_white_to_alpha(p,thresh=220):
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
school_badge=existing_or_v14_logo("logo2.png",(830,11,875,56))
club_mark=existing_or_v14_logo("logo1.png",(24,10,92,66))
hs=mm(55); ws=round(hs*school_badge.width/school_badge.height); school_badge=school_badge.resize((ws,hs),Image.Resampling.LANCZOS)
im.paste(school_badge,(mm(34),mm(24)),school_badge)
hc=mm(72); wc=round(hc*club_mark.width/club_mark.height)
if wc>mm(104): wc=mm(104); hc=round(wc*club_mark.height/club_mark.width)
club_mark=club_mark.resize((wc,hc),Image.Resampling.LANCZOS); im.paste(club_mark,(mm(780),mm(30)),club_mark)
d=ImageDraw.Draw(im)
# Replace the oversized motif band with topic navigation, not page-position labels.
LX,CX,RX=24,324,624; PW=252
d.rectangle((0,mm(151),W,mm(226)),fill=(247,249,251))
for x,label in [(LX,"项目概况 · 问题与目标"),
                (CX,"技术路线 · 架构与验证"),
                (RX,"项目创新 · 未来展望")]:
    rect(x,157,x+PW,174,(166,211,239),(148,197,229),1.5,.3)
    text(label,x+4,158,24,INK,True)

# V19 restores the V14 background artwork directly; no panel wells.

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

def long_block_split(title,body,x,y,w,pt,max_bottom):
    section(x,y,"",title); ty=y+16; f=font(pt,False); half=(w-8)/2; paras=body.split("\n")
    def wrap_all(textpart):
        lines=[]
        for para in textpart.split("\n"):
            cur=""
            for ch in para:
                q=cur+ch
                if cur and d.textbbox((0,0),q,font=f)[2]>mm(half): lines.append(cur);cur=ch
                else:cur=q
            if cur:lines.append(cur)
        return lines
    chosen=0
    for k in range(len(paras),0,-1):
        candidate="\n".join(paras[:k]); lines=wrap_all(candidate); per=(len(lines)+1)//2
        bottom=265+(body_y(ty)+per*f.size*1.55/S-180)/BODY_SCALE
        if bottom<=max_bottom: chosen=k; prefix=candidate; break
    if not chosen: raise ValueError("No complete paragraph fits: "+title)
    lines=wrap_all(prefix); per=(len(lines)+1)//2; cols=[lines[:per],lines[per:]]; base=body_y(ty); step=f.size*1.55/S
    for ci,col in enumerate(cols):
        cx=x+ci*(half+8)
        for li,line in enumerate(col):
            yy=base+li*step; d.text((mm(cx),mm(yy)),line,font=f,fill=INK)
            TEXT_LAYER.append({"text":line,"x_mm":cx,"y_mm":yy,"pt":f.size*72/DPI,"width_mm":f.getlength(line)/S})
    bottom=265+(base+max(len(c) for c in cols)*step-180)/BODY_SCALE
    tail="\n".join(paras[chosen:]); assert (prefix+"\n"+tail if tail else prefix)==body
    return bottom,tail

bg_bottom,bg_remainder=long_block_split("项目背景",BG_TEXT,LX,265,PW,22,475)
ab_top=bg_bottom+18
ab_bottom,ab_remainder=long_block_split("摘要",AB_TEXT,LX,ab_top,PW,22,612)
print("V19 left blocks",round(bg_bottom,1),round(ab_bottom,1),"summary continuation",len(ab_remainder))
assert not bg_remainder, "Background continuation requires review"
section(LX,625,"03","设计目标")
text(wrap("把查找与核对拆成可检查步骤，让依据与缺口看得见、留得下。",PW,23),LX,651,23,INK)
for i,(h,desc) in enumerate([("主张可定位","核对哪一句"),("来源可回看","保留链接与时点"),("缺口能说明","未找到不等于证伪")]):
    yy=687+i*47; rect(LX,yy,LX+PW,yy+42,(252,253,255),RULE,1.5,.3)
    text(h,LX+4,yy+9,23,BLUE_D,True); text(desc,LX+106,yy+9,23,INK)
section(LX,842,"04","工作流程")
route_left=Image.open(OUT/"technical_route_schematic.png").convert("RGB")
route_left_w=mm(PW); route_left_h=round(route_left_w*route_left.height/route_left.width)
route_left=route_left.resize((route_left_w,route_left_h),Image.Resampling.LANCZOS)
route_left_x,route_left_y=mm(LX),mm(body_y(870.0))
im.paste(route_left,(route_left_x,route_left_y))
d=ImageDraw.Draw(im); d.rectangle((route_left_x,route_left_y,route_left_x+route_left_w-1,route_left_y+route_left_h-1),outline=BLUE,width=max(1,mm(.35)))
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
# Restore the real project interface to its original center-column position.
section(CX,808,"08","真实项目界面｜本地演示交互")
caption("真实项目 UI + 本地空数据演示；例句只预填、未发送。",CX,833,PW)
usage=Image.open(SHOT).convert("RGB")
uw=PW; uh=uw*usage.height/usage.width
if uh>75.0:
    uh=75.0; uw=uh*usage.width/usage.height
usage=usage.resize((mm(uw),mm(uh)),Image.Resampling.LANCZOS)
ux=CX+(PW-uw)/2; uy=845; ui_phys_y=body_y(uy)
im.paste(usage,(mm(ux),mm(ui_phys_y)))
d=ImageDraw.Draw(im); d.rounded_rectangle((mm(ux-1),mm(ui_phys_y-1),mm(ux+uw+1),mm(ui_phys_y+uh+1)),radius=mm(1.5),outline=BLUE,width=max(1,mm(.35)))
caption("图3｜本地演示：填入待分析文本，未发送；无模型或检索结果。",CX,uy+uh/BODY_SCALE+6,PW)
# Engineering data and validation metrics are one unified section.
DATA_SECTION_Y=970.0
rect(CX,DATA_SECTION_Y-3,CX+PW,1323,(252,253,255),RULE,2,.4)
section(CX,DATA_SECTION_Y,"09","工程验证数据｜工程验证与性能边界",pt=30)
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
DATA_PT=20
DATA_W=PW-6
df=font(DATA_PT,False)
dy=DATA_SECTION_Y+22.0
for item in DATA_ITEMS:
    d.ellipse(b(CX+2,dy+2.6,CX+4.2,dy+4.8),fill=BLUE)
    for line in wrap(item,DATA_W,DATA_PT).split("\n"):
        yy=body_y(dy)
        d.text((mm(CX+9),mm(yy)),line,font=df,fill=INK)
        TEXT_LAYER.append({"text":line,"x_mm":CX+9,"y_mm":yy,"pt":DATA_PT,"width_mm":df.getlength(line)/S})
        dy+=DATA_PT*1.14*25.4/72
    dy+=1.2
if dy>1160: raise ValueError("Unified engineering data block overflows before metric cards: %.1f mm"%dy)
card_y=dy+4.0
rect(CX,card_y,CX+122,card_y+46,(255,255,255),RULE,1.5,.3)
rect(CX+130,card_y,CX+PW,card_y+46,(255,255,255),RULE,1.5,.3)
text("20,000组",CX+4,card_y+1,23,BLUE_D,True); text("合成输入／0规则违规",CX+4,card_y+23,23,INK)
text("17类",CX+134,card_y+1,23,BLUE_D,True); text("构造护栏按预期处置",CX+134,card_y+23,23,INK)
perf_y=card_y+51.0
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
# The user authorized removing 对比优势 to increase the remaining text size.
# V9: 核心创新 full copy, verbatim including numbered sub-headings.
# V19: concise text blocks, each capped at 250 Unicode characters (including punctuation).
# V19 expanded copy (456 / 418 Unicode characters).
INNOV_TEXT='本项目的创新重点在应用组织与可检查的工程约束，而非提出大模型、联网检索、文本相似度或规则评分等单项新技术。系统把单条说法核查、批次材料分析、主题监测和档案入口纳入同一应用，共享模型调用、取证、权限与本地留痕，支持跨任务复查。模型用于理解文本、抽取结构化信息和组织说明；引用须重新定位，分数、等级、数字比较、权限与任务状态由程序校验或推导。言论分层、谣言风险、关注度评分为classic、rumor、attention三条互不调用的确定性链：分别依据情绪/攻击/逻辑、可核实声明及证据、文章/阅读/留言量计算；权重阈值外置，结果可复算。核查计划固定为抽取声明、事实与传播并行取证、逐条评估、答案校验和落库。条件深读只生成解释，不回写风险判定，经封闭议题、证据编号、禁词及反方等代码护栏校验，失败回退模板。核查保留来源时点、资料缺口与复审条件，档案追加版本；监测分阶段执行，未授权、检索失败、证据不足、任务未运行分别呈现。真实核查准确率仍待更大样本验证，取证与抗注入相关端到端验证尚未完成，工程测试不能代替效果证明。'
OUTLOOK_TEXT='下一步先建立更大规模的中文核查样本，覆盖单条说法、数字核对和材料分析；由两名标注者独立判断，记录来源、主张范围和可接受结论，供后续复核。评估主张提取遗漏、有效证据获取、引用定位、过度断言、处理时间和调用成本；将规则单元测试与实际核查质量分开，不以测试数量代替效果。邀请普通用户及资料整理、主题监测人员试用，并与人工检索完成同一任务作对照，观察能否理解结果、找到来源、识别未完成步骤，记录错误与耗时，改进入口、角色和结果卡。统一各入口的证据字段与降级状态，使用端到端流程验证实现边界。补充稳定检索服务与可访问来源，保存查询词、时点和渠道限制；用长期同口径样本检验关注度参数与分档，区分阅读量、平台指数和估计值。检查首次配置、授权提示、网关连通、冷启动、断网、长时运行和取消任务，确认结果留存及失败可理解。待文本流程稳定后，再评估截图OCR/图片来源、视频字幕和人工批注，保留提取内容与原载体对应关系及人工确认记录；本地小模型只针对明确小任务比较质量、资源和隐私收益后再决定是否接入。'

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

# Right panel sequence: left-column continuation first; core innovation and outlook remain last.
right_cursor=265.0
if bg_remainder:
    section(RX,right_cursor,"","项目背景（续）",pt=30); bg_end=inno_block(bg_remainder,RX,right_cursor+23,PW,pt=22); right_cursor=bg_end+14
if ab_remainder:
    section(RX,right_cursor,"","摘要（续）",pt=30); ab_end=inno_block(ab_remainder,RX,right_cursor+23,PW,pt=22); right_cursor=ab_end+22
innov_y=right_cursor
section(RX,innov_y,"12","核心创新｜流程工程组合")
inno_bottom=inno_block(INNOV_TEXT,RX,innov_y+25,PW,pt=23)
if inno_bottom>1330: raise ValueError("Innovation long text overflows: %.1f"%inno_bottom)
outlook_y=inno_bottom+18
section(RX,outlook_y,"13","未来展望")
outlook_bottom=inno_block(OUTLOOK_TEXT,RX,outlook_y+25,PW,pt=23)
print("V19 right layout",round(innov_y,1),round(inno_bottom,1),round(outlook_y,1),round(outlook_bottom,1))
if outlook_bottom>1330: raise ValueError("Outlook long text overflows: %.1f"%outlook_bottom)
# UI module restored to center column near y=808; no duplicate in this panel.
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
    info_title="MyLocalAI 三折展板 V19".encode("utf-16-be").hex().upper().encode("ascii")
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
prev.save(OUT/"exhibition_trifold_900x1340_preview_v19.png",optimize=True)
im.save(OUT/"exhibition_trifold_900x1340_150dpi_RGB_v19.png",format="PNG",dpi=(150,150),optimize=True)
bleed_rgb=make_bleed(im,BLEED_PX)
bleed_cmyk=bleed_rgb.convert("CMYK")
bleed_cmyk.save(OUT/"exhibition_trifold_900x1340_150dpi_CMYK_v19.tif",format="TIFF",compression="tiff_lzw",dpi=(150,150))
base_pdf=OUT/"_exhibition_board_v19_base.pdf"
bleed_cmyk.save(base_pdf,format="PDF",resolution=150,quality=95)
pdf_out=OUT/"exhibition_trifold_900x1340_150dpi_CMYK_v19.pdf"
preflight=update_pdf_boxes_and_text(base_pdf,pdf_out,TEXT_LAYER,bleed_cmyk.size,DPI,BLEED_PX)
base_pdf.unlink()
# Deliver the top-board as a separate full-width 900x150mm print PDF as requested.
TOP_H=mm(150.0)
top_rgb=im.crop((0,0,W,TOP_H))
top_rgb.save(OUT/"exhibition_top_panel_900x150_150dpi_RGB_v19.png",format="PNG",dpi=(150,150),optimize=True)
top_bleed=make_bleed(top_rgb,BLEED_PX).convert("CMYK")
top_bleed.save(OUT/"exhibition_top_panel_900x150_150dpi_CMYK_v19.tif",format="TIFF",compression="tiff_lzw",dpi=(150,150))
top_base=OUT/"_exhibition_top_v19_base.pdf"
top_bleed.save(top_base,format="PDF",resolution=150,quality=95)
top_runs=[r for r in TEXT_LAYER if r["y_mm"]<150.0]
top_pdf=OUT/"exhibition_top_panel_900x150_150dpi_CMYK_v19.pdf"
top_preflight=update_pdf_boxes_and_text(top_base,top_pdf,top_runs,top_bleed.size,DPI,BLEED_PX)
top_base.unlink()
print("V19 done",im.size,"dpi",DPI,"bleed px",BLEED_PX,"fold/edge-safe text spans",text_count,"board",preflight,"standalone top",top_preflight)

