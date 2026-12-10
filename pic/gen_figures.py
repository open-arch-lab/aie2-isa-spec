import sys
CJK='Noto Sans CJK SC, sans-serif'; MONO='DejaVu Sans Mono, monospace'
def T(x,y,s,size=12,font=CJK,anchor='start',fill='#000000'):
    s=s.replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')
    return f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-family="{font}" font-size="{size}" fill="{fill}">{s}</text>'
def R(x,y,w,h,dash=False):
    d=' stroke-dasharray="4,3"' if dash else ''
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="#FFFFFF" stroke="#000000" stroke-width="1"{d}/>'
def L(x1,y1,x2,y2,arrow=False):
    s=f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#000000" stroke-width="1"/>'
    if arrow: s+=f'<polygon points="{x2-4},{y2-7} {x2+4},{y2-7} {x2},{y2}" fill="#000000"/>'
    return s
def svg(w,h,body):
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">\n<rect x="0" y="0" width="{w}" height="{h}" fill="#FFFFFF"/>\n'+'\n'.join(body)+'\n</svg>\n'

# ---- VLIW 包长与流水线 ----
b=[T(20,28,'(a) 指令包长度由最低若干位区分（小端，16-bit 对齐）',15)]
rows=[('16-bit',2,'0001','nop'),('32-bit',4,'1001','1 槽'),('48-bit',6,'x101','2 槽或 1 个 lng'),('64-bit',8,'0011','2～3 槽'),('80-bit',10,'1011','3 槽'),('96-bit',12,'0111','4 槽'),('112-bit',14,'1111','5 槽'),('128-bit',16,'xxx0','6 槽')]
unit=40; y=48
for name,B,code,desc in rows:
    b.append(T(20,y+16,name,12,MONO))
    b.append(R(100,y,B*unit,22)); b.append(L(100+B*unit-60,y,100+B*unit-60,y+22))
    b.append(T(100+B*unit-30,y+16,code,11,MONO,'middle'))
    b.append(T(100+B*unit+10,y+16,desc,11,CJK) if B==2 else T(100+(B*unit-60)/2,y+16,desc,11,CJK,'middle'))
    y+=28
# 128-bit 槽布局
y+=6; b.append(T(20,y+16,'128-bit 槽序',12)); x=100
for s,w in [('ldb 16',16),('lda 21',21),('st 21',21),('alu 20',20),('mv 22',22),('',1),('vec 26',26),('',1)]:
    ww=w*640/128; b.append(R(x,y,ww,22))
    if s: b.append(T(x+ww/2,y+16,s,11,MONO,'middle'))
    x+=ww
b.append(T(x+8,y+16,'← bit 0',11))
y+=56
b.append(T(20,y,'(b) 读写所在流水级（R = 读操作数，W = 写回）',15))
y+=14; X0=230; S=72
for i in range(9): b.append(T(X0+i*S+S/2,y+14,f'E{i+1}',12,MONO,'middle'))
b.append(L(X0,y+20,X0+9*S,y+20)); y+=26
ops=[('标量 add / and',[(1,'R / W')]),('mul、mv 槽向量',[(1,'R'),(2,'W')]),('整数 vmac',[(1,'R x,y'),(3,'R cm'),(5,'W cm')]),('浮点 vmac.f',[(1,'R x,y'),(3,'R bm'),(6,'W bm')]),('lda / vlda',[(1,'AGU'),(7,'W')]),('vlda.ups',[(1,'AGU'),(7,'R s'),(8,'R crSat'),(9,'W')])]
for name,cells in ops:
    b.append(T(20,y+16,name,12))
    for st,lab in cells: b.append(R(X0+(st-1)*S+4,y,S-8,22)); b.append(T(X0+(st-1)*S+S/2,y+16,lab,11,MONO,'middle'))
    y+=30
b.append(T(20,y+14,'依赖两条指令的最小发射间隔 = 写回级 − 读取级 + 1 − 旁路节省拍数。',12,CJK,fill='#444444'))
b.append(T(20,y+34,'例：同一 cm 上 vmac→vmac 为 5−3+1−1 = 2 拍；同一 bm 上 vmac.f→vmac.f 为 6−3+1 = 4 拍。',12,CJK,fill='#444444'))
b.append(T(20,y+54,'分支（j / jl / jz / jnz / ret）后紧跟 5 个延迟槽包，无论是否跳转都会执行。',12,CJK,fill='#444444'))
open(sys.argv[1]+'/aie2-vliw-pipeline.svg','w').write(svg(900,y+70,b))

# ---- VMAC 数据通路 ----
b=[T(20,28,'(a) vec 槽矩阵乘累加数据通路',15)]
b+= [R(30,50,190,50),T(125,70,'A：x / y',13,CJK,'middle'),T(125,90,'例 INT8：4×8',11,CJK,'middle'),
     R(250,50,190,50),T(345,70,'B：x / qx（稀疏）',13,CJK,'middle'),T(345,90,'例 INT8：8×8',11,CJK,'middle'),
     L(125,100,190,140,True),L(345,100,280,140,True),
     R(60,140,350,64),T(235,164,'乘法树 + 累加',13,CJK,'middle'),T(235,188,'C = ±acc ± Σk A[m,k]·B[k,n]',12,MONO,'middle'),
     L(235,204,235,240,True),
     R(60,240,350,50),T(235,262,'累加器 am / bm / cm',13,CJK,'middle'),T(235,280,'模式与符号由 conf 控制字选择',11,CJK,'middle'),
     T(30,322,'同一累加器上背靠背 vmac 至少隔 2 拍（整数）或 4 拍（bf16，工具链模型）；',12,CJK,fill='#444444'),
     T(30,342,'交替使用多个累加器时，每拍可发射一条 vmac。',12,CJK,fill='#444444'),
     L(470,20,470,350,False).replace('#000000','#BBBBBB',1)]
b.append(T(490,28,'(b) 常用矩阵形状（M×K×N）与每条指令乘加数',15))
hdr=['A × B','M×K×N','累加器','MAC/条']; xs=[490,600,700,800]
for x,h in zip(xs,hdr): b.append(T(x,60,h,12))
b.append(L(490,68,880,68))
data=[('int8×int8','4×8×8','cm acc32','256'),('int8×int8 稀疏','4×16×8','cm acc32','512*'),('int8×int4','4×16×8','cm acc32','512'),('int16×int8','4×4×8','cm acc32','128'),('int16×int16','4×2×8','cm acc32','64'),('bf16×bf16','4×8×4','bm fp32','128')]
y=90
for r in data:
    for x,c in zip(xs,r): b.append(T(x,y,c,12,MONO if x>490 else CJK))
    y+=26
b.append(L(490,y-14,880,y-14)); b.append(T(490,y+6,'* 按稠密等效计算。每拍吞吐属于实现参数，见 §7 实现说明。',11,CJK,fill='#444444'))
open(sys.argv[1]+'/aie2-vmac-datapath.svg','w').write(svg(900,360,b))

# ---- 总览 ----
b=[T(20,28,'(a) 取指、译码与六个发射槽',15)]
b+=[R(20,44,200,40),T(120,69,'程序存储器 16 KB',12,CJK,'middle'),L(220,64,260,64,False),
    f'<polygon points="253,60 253,68 260,64" fill="#000000"/>',
    R(260,44,300,40),T(410,69,'VLIW 解包：16～128 bit，8 档',12,CJK,'middle'),
    R(600,44,280,40),T(740,62,'PC / ls / le / lc / lr',12,MONO,'middle'),T(740,78,'无分支预测，5 个延迟槽',11,CJK,'middle')]
slots=[('lda','21b','载入 A，AGU-A'),('ldb','16b','载入 B，AGU-B'),('st','21b','存储，SRS，流'),('alu','20b','标量，锁'),('mv','22b','1D 向量，搬运'),('vec','26b','矩阵乘累加')]
x=20; w=138
for n,bits,d in slots:
    b+=[R(x,104,w,56),T(x+w/2,124,f'{n}（{bits}）',12,MONO,'middle'),T(x+w/2,146,d,11,CJK,'middle')]
    x+=w+6
b+=[R(20+3*(w+6),168,2*w+6,26,True),T(20+3*(w+6)+w+3,186,'lng 42b = alu + mv：movxm、j、jl',11,CJK,'middle')]
b.append(T(20,228,'(b) 寄存器',15))
regs=[('标量与控制',['r0..r31（32b）','l0..l7 = r 奇:偶','s0..s3，cr*，sr*','lr sp dp ls le lc']),('AGU（20b）',['p0..p7','m0..m7','dj / dn / dc 0..7','d0..7，d0_3d..d3_3d']),('向量与掩码',['wl/wh 0..11（256b）','x0..x11（512b）','y2..y5（1024b）','q0..q3，qx0..qx3']),('累加器',['am 0..8 ×4（256b）','bm 0..8 ×2（512b）','cm0..cm8（1024b）','acc32/acc64/fp32'])]
x=20; w=212
for t,items in regs:
    b+=[R(x,240,w,110),T(x+10,260,t,12)]
    for i,it in enumerate(items): b.append(T(x+10,282+i*18,it,11,MONO))
    x+=w+10
b.append(T(20,384,'(c) 存储与互连',15))
b+=[R(20,396,280,50),T(30,416,'本地 SRAM 64 KB（4×16 KB 逻辑 Bank）',12),T(30,436,'另可访问北、南、西三个相邻存储模块',11,CJK,fill='#444444'),
    R(310,396,280,50),T(320,416,'Cascade 512b',12),T(320,436,'西→东、北→南，阵列边缘终止',11,CJK,fill='#444444'),
    R(600,396,280,50),T(610,416,'AXI-Stream 32b',12),T(610,436,'电路直连或按包头匹配转发',11,CJK,fill='#444444')]
open(sys.argv[1]+'/aie2-arch-overview.svg','w').write(svg(900,466,b))

# ---- 寄存器别名 ----
b=[T(20,28,'(a) 向量与掩码寄存器（低位在右）',15)]
y=46
def row(y,cells):
    out=[]
    for x,w,s in cells: out+= [R(x,y,w,24),T(x+w/2,y+17,s,11,MONO,'middle')]
    return out
b+=[T(20,y+12,'k = 0..3：x 与 q 拼成 640-bit qx',11,CJK,fill='#444444')]; y+=22
b+=row(y,[(20,110,'q k (128b)'),(140,160,'wh k (256b)'),(300,160,'wl k (256b)')]); b.append(T(470,y+17,'x k = [wh k, wl k]；qx k = [q k, x k]',11,MONO)); y+=40
b+=[T(20,y+12,'k = 4..11：两个相邻 x 拼成 y（不存在 y0、y1）',11,CJK,fill='#444444')]; y+=22
b+=row(y,[(20,140,'wh 2j+1'),(160,140,'wl 2j+1'),(300,140,'wh 2j'),(440,140,'wl 2j')])
b.append(T(590,y+17,'y j = [x 2j+1, x 2j]，j = 2..5',11,MONO)); y+=56
b.append(T(20,y,'(b) 累加器（k = 0..8）',15)); y+=14
b+=row(y,[(20,640,'cm k (1024b)')]); y+=28
b+=row(y,[(20,320,'bmh k [1023:512]'),(340,320,'bml k [511:0]')]); y+=28
b+=row(y,[(20,160,'amhh k'),(180,160,'amhl k'),(340,160,'amlh k'),(500,160,'amll k')]); y+=40
b.append(T(20,y,'vshuffle、vbcstshfl 的目的字段只能编码 bm0..bm7。',11,CJK,fill='#444444')); y+=30
b.append(T(20,y,'(c) 标量寄存器对与 AGU 描述符',15)); y+=14
b+=row(y,[(20,160,'r 2k+17'),(180,160,'r 2k+16')]); b.append(T(350,y+17,'l k，k = 0..7（只由 r16..r31 组成）',11,MONO)); y+=32
b+=row(y,[(20,120,'dc k'),(140,120,'dj k'),(260,120,'dn k'),(380,120,'m k')]); b.append(T(510,y+17,'d k（2D，80b）',11,MONO)); y+=32
b+=row(y,[(20,240,'d k+4'),(260,240,'d k')]); b.append(T(510,y+17,'d k_3d（3D，160b），k = 0..3',11,MONO)); y+=40
open(sys.argv[1]+'/aie2-register-aliasing.svg','w').write(svg(900,y,b))
