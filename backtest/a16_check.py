# Independent recomputation: written from 16d text only, no import of the engine; weights form, no units.
import pandas as pd, numpy as np, glob, sys
import pathlib; R=str(pathlib.Path(__file__).resolve().parent/'data_local'/'a16')+'/'
D={f.split('/')[-1][:-8]:pd.read_parquet(f).set_index('ts') for f in glob.glob(R+'k1d/*.parquet')}
idx=pd.date_range('2020-01-01','2026-03-31',freq='D',tz='UTC')
rowsS={}
members={}
for m in pd.date_range('2021-02-01','2026-03-01',freq='MS',tz='UTC'):
    c=[]
    for s,d in D.items():
        if d.index[0]<=m-pd.Timedelta(days=365) and (m-pd.Timedelta(days=1)) in d.index:
            w=d.qv.reindex(pd.date_range(m-pd.Timedelta(days=30),m-pd.Timedelta(days=1),freq='D')).fillna(0)
            v=float(np.median(w))
            if v>=2e6: c.append((-v,s))
    members[m]=[s for _,s in sorted(c)[:20]]
syms=sorted({s for v in members.values() for s in v})
tot=0; 
W=pd.DataFrame(0.0,idx,syms)
for s in syms:
    c=D[s].close.reindex(idx); st=pd.Series(0.0,idx)
    for n in (5,10,20,30,60,90,150,250,360):
        a=c.to_numpy(); inpos=False; ts=None
        for i in range(n-1,len(a)):
            win=a[i-n+1:i+1]
            if np.isnan(win).any(): inpos=False; continue
            mid=.5*(win.max()+win.min())
            if inpos and a[i]<ts: inpos=False
            elif not inpos and a[i]==win.max(): inpos=True; ts=mid
            if inpos: ts=max(ts,mid); st.iloc[i]+=1/9
    vol=np.log(c/c.shift()).rolling(90).std()*365**.5
    W[s]=(st*np.minimum(.25/vol,2)).fillna(0)
W=W.shift(1).fillna(0)
for m,v in members.items():
    sel=(W.index>=m)&(W.index<m+pd.offsets.MonthBegin(1))
    mask=pd.Series(0.0,syms); mask[v]=1/len(v); W.loc[sel]=W.loc[sel]*mask
W=W.loc['2021-02-01':]
O=pd.DataFrame({s:D[s].open.reindex(idx) for s in syms}); C=pd.DataFrame({s:D[s].close.reindex(idx) for s in syms})
N=O.shift(-1).fillna(C); ret=(N/O-1).fillna(0).loc[W.index]; W=W.where(O.loc[W.index].notna(),0)
F=pd.DataFrame({s:(lambda f:f.rate.groupby(((f.ts.dt.round('h'))-pd.Timedelta(minutes=30)).dt.floor('D')).sum())(pd.read_parquet(R+f'fund/{s}.parquet')) for s in syms}).reindex(W.index).fillna(0)
fee=pd.Series({s:6.5e-4 if s in('BTCUSDT','ETHUSDT') else 8.5e-4 for s in syms})
turn=(W-(W.shift()*(1+ret.shift())).fillna(0)).abs()
r=(W*ret-W*F-turn*fee).sum(axis=1)
print('independent (daily full rebalance, no 20pct band): Sharpe %.3f ann %.4f vol %.4f'%(r.mean()/r.std()*365**.5,r.mean()*365,r.std()*365**.5))
p=pd.read_csv(R+'primary_returns.csv',index_col=0).iloc[:,0].to_numpy()
print('corr with engine',np.corrcoef(p,r)[0,1],'engine',p.mean()/p.std(ddof=1)*365**.5)
import scipy.stats as S
print('t-stat',p.mean()/p.std(ddof=1)*len(p)**.5)
