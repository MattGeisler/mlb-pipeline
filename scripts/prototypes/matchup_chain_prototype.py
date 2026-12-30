"""Prototype for docs/matchup-scorecard.md section 5.6 — NOT production code.

Exists to answer one architectural question: does the matchup model force a Python
modelling runtime into a pipeline that is deliberately pure SQL? It does not. The count
graph is a DAG (balls and strikes only increase), so the twelve non-absorbing states
solve in a single forward pass; the only cycle is the two-strike foul self-loop, which
has the closed form 1/(1 - p_foul). No iteration, no matrix solve, no numpy — which is
just as well, since numpy/scipy/pandas/sklearn are absent from both the bare-host .venv
and the Dagster container.

Run read-only against the live warehouse. Measured on burrow 2026-09-13, 483 qualified
batters x 607 qualified pitchers = 293,181 matchups: components 0.5s, convolution 16.3s,
chain solve 2.1s, peak RSS 3.94 GiB. Probabilities sum to exactly 1.0 and the projected
league outcome mix reproduces the observed 2026 season within ~1.8pp on K and ~0.6pp
elsewhere.

THE TRAP THIS FOUND, and the reason this file is worth keeping: component tables must be
materialised DENSE over their full cell grid, with unobserved cells carrying the prior.
Shrinkage of the form (n + prior*k)/(total + k) only normalises when every cell of the
group is present. Built from observed rows alone it silently stops summing to one — this
run produced a 9.8% strikeout rate, then 14.3%, against an actual 22.0%, with no error
and no warning, mass draining through arsenal cells a pitcher had never thrown. Only an
explicit sum-to-one assertion caught it. Every component model in the real build needs
`sum(p) = 1` as a first-class dbt test, not a debugging step.

The modelling here is deliberately crude (three pitch groups, three zone regions, fixed
shrinkage constants, no HBP, no park). It exercises the computational SHAPE, not the
model. Fidelity is phases 1-2.
"""
import duckdb, time, json

STATES = sorted({(b,s) for b in range(4) for s in range(3)}, key=lambda x:(x[0]+x[1], x[0]))
K_B, K_P = 150.0, 200.0

SETUP = f"""
create or replace temp table base as
select batter, pitcher, stand, count_pre_balls b, count_pre_strikes s,
  case when pitch_type in ('FF','SI','FC','FA') then 'FB'
       when pitch_type in ('SL','ST','CU','KC','SV','CS') then 'BRK' else 'OFF' end grp,
  case when abs(plate_x)<=0.83 and plate_z between sz_bot and sz_top then 'IN'
       when abs(plate_x)<=1.4 and plate_z between sz_bot-0.5 and sz_top+0.5 then 'SH'
       else 'CH' end zreg,
  pitch_call in ('foul','hit_into_play','swinging_strike','swinging_strike_blocked',
    'foul_tip','foul_bunt','bunt_foul_tip','missed_bunt') swung,
  pitch_call in ('swinging_strike','swinging_strike_blocked','missed_bunt') missed,
  pitch_call in ('foul','foul_tip','foul_bunt','bunt_foul_tip') fouled,
  pitch_call='hit_into_play' bip, pitch_call='called_strike' cs, launch_angle,
  case when events='Home Run' then 'HR'
       when events in ('Single','Double','Triple') then 'HIT'
       when launch_angle<10 then 'GB' else 'AIR' end bipcls
from di.stg_pitch
where game_year=2026 and plate_x is not null and count_pre_balls<4 and count_pre_strikes<3;

create or replace temp table lg_swing as select grp,zreg,b,s,avg(swung::int) p from base group by 1,2,3,4;
create or replace temp table lg_so as select grp,zreg,avg(missed::int) p_miss,avg(fouled::int) p_foul from base where swung group by 1,2;
create or replace temp table lg_take as select zreg,avg(cs::int) p_cs from base where not swung group by 1;
create or replace temp table lg_bip as select grp,zreg,
  avg((bipcls='GB')::int) p_gb, avg((bipcls='AIR')::int) p_air,
  avg((bipcls='HIT')::int) p_hit, avg((bipcls='HR')::int) p_hr
  from base where bip and launch_angle is not null group by 1,2;

create or replace temp table bat_swing as select x.batter,x.grp,x.zreg,x.b,x.s,
  (x.k+l.p*{K_B})/(x.n+{K_B}) p_swing
  from (select batter,grp,zreg,b,s,sum(swung::int) k,count(*) n from base group by 1,2,3,4,5) x
  join lg_swing l using (grp,zreg,b,s);
create or replace temp table bat_so as select x.batter,x.grp,x.zreg,
  (x.km+l.p_miss*{K_B})/(x.n+{K_B}) p_miss,(x.kf+l.p_foul*{K_B})/(x.n+{K_B}) p_foul
  from (select batter,grp,zreg,sum(missed::int) km,sum(fouled::int) kf,count(*) n
        from base where swung group by 1,2,3) x join lg_so l using (grp,zreg);
create or replace temp table bat_bip as select x.batter,x.grp,x.zreg,
  (x.kg+l.p_gb*{K_B})/(x.n+{K_B}) p_gb,(x.ka+l.p_air*{K_B})/(x.n+{K_B}) p_air,
  (x.kh+l.p_hit*{K_B})/(x.n+{K_B}) p_hit,(x.kr+l.p_hr*{K_B})/(x.n+{K_B}) p_hr
  from (select batter,grp,zreg,sum((bipcls='GB')::int) kg,sum((bipcls='AIR')::int) ka,
          sum((bipcls='HIT')::int) kh,sum((bipcls='HR')::int) kr,count(*) n
        from base where bip and launch_angle is not null group by 1,2,3) x
  join lg_bip l using (grp,zreg);

create or replace temp table lg_mix as select stand,b,s,grp,zreg,
  count(*)*1.0/sum(count(*)) over (partition by stand,b,s) p from base group by 1,2,3,4,5;
create or replace temp table ars_obs as select pitcher,stand,b,s,grp,zreg,count(*) n
  from base group by 1,2,3,4,5,6;
create or replace temp table ars_tot as select pitcher,stand,b,s,sum(n) tot from ars_obs group by 1,2,3,4;
create or replace temp table arsenal as
  select qp.pitcher, g.stand, g.b, g.s, g.grp, g.zreg,
    (coalesce(o.n,0) + g.p*{K_P}) / (coalesce(t.tot,0) + {K_P}) p_mix
  from (select pitcher from base group by 1 having count(*)>=200) qp
  cross join lg_mix g
  left join ars_obs o on o.pitcher=qp.pitcher and o.stand=g.stand and o.b=g.b and o.s=g.s
                     and o.grp=g.grp and o.zreg=g.zreg
  left join ars_tot t on t.pitcher=qp.pitcher and t.stand=g.stand and t.b=g.b and t.s=g.s;

create or replace temp table qual_bat as select batter, any_value(stand) stand, count(*) n
  from base group by 1 having count(*)>=300;
create or replace temp table qual_pit as select pitcher, count(*) n from base group by 1 having count(*)>=200;
"""

CONV = """
create or replace temp table pp as
select qb.batter, a.pitcher, a.b, a.s,
  sum(a.p_mix*(1-SW)*(1-tk.p_cs))                    p_ball,
  sum(a.p_mix*((1-SW)*tk.p_cs + SW*MI))              p_strike,
  sum(a.p_mix*SW*FO)                                 p_foul,
  sum(a.p_mix*SW*(1-MI-FO)*GB)                       p_gb,
  sum(a.p_mix*SW*(1-MI-FO)*AI)                       p_air,
  sum(a.p_mix*SW*(1-MI-FO)*HI)                       p_hit,
  sum(a.p_mix*SW*(1-MI-FO)*HR)                       p_hr
from qual_bat qb
join arsenal a on a.stand=qb.stand
join qual_pit qp on qp.pitcher=a.pitcher
join lg_take  tk on tk.zreg=a.zreg
join lg_swing lsw on lsw.grp=a.grp and lsw.zreg=a.zreg and lsw.b=a.b and lsw.s=a.s
join lg_so    lso on lso.grp=a.grp and lso.zreg=a.zreg
join lg_bip   lbb on lbb.grp=a.grp and lbb.zreg=a.zreg
left join bat_swing sw on sw.batter=qb.batter and sw.grp=a.grp and sw.zreg=a.zreg and sw.b=a.b and sw.s=a.s
left join bat_so   so on so.batter=qb.batter and so.grp=a.grp and so.zreg=a.zreg
left join bat_bip  bb on bb.batter=qb.batter and bb.grp=a.grp and bb.zreg=a.zreg
group by 1,2,3,4;
"""
CONV = (CONV.replace("SW", "coalesce(sw.p_swing, lsw.p)")
            .replace("MI", "coalesce(so.p_miss, lso.p_miss)")
            .replace("FO", "coalesce(so.p_foul, lso.p_foul)")
            .replace("GB", "coalesce(bb.p_gb,  lbb.p_gb)")
            .replace("AI", "coalesce(bb.p_air, lbb.p_air)")
            .replace("HI", "coalesce(bb.p_hit, lbb.p_hit)")
            .replace("HR", "coalesce(bb.p_hr,  lbb.p_hr)"))

def chain_sql():
    eff = []
    for (b, s) in STATES:
        d = "(1-p_foul)" if s == 2 else "1"
        adv_s = "p_strike" if s == 2 else "(p_strike+p_foul)"
        eff.append(
            f"select batter,pitcher,{b} b,{s} s, {adv_s}/{d} a_strike, p_ball/{d} a_ball, "
            f"p_gb/{d} a_gb, p_air/{d} a_air, p_hit/{d} a_hit, p_hr/{d} a_hr "
            f"from pp where b={b} and s={s}")
    parts = ["create or replace temp table eff as\n" + "\nunion all\n".join(eff) + ";"]

    ctes = ["select batter,pitcher, 1.0 as r_0_0 from (select distinct batter,pitcher from pp) t0"]
    have = [(0, 0)]
    for (b, s) in STATES[1:]:
        prev = ", ".join(f"c.r_{x}_{y}" for x, y in have)
        t, j = [], ""
        if b > 0 and (b - 1, s) in have:
            t.append(f"c.r_{b-1}_{s}*e.a_ball")
            j += (f" left join eff e on e.batter=c.batter and e.pitcher=c.pitcher "
                  f"and e.b={b-1} and e.s={s}")
        if s > 0 and (b, s - 1) in have:
            t.append(f"c.r_{b}_{s-1}*e2.a_strike")
            j += (f" left join eff e2 on e2.batter=c.batter and e2.pitcher=c.pitcher "
                  f"and e2.b={b} and e2.s={s-1}")
        ctes.append(f"select c.batter,c.pitcher,{prev}, coalesce({' + '.join(t)},0) as r_{b}_{s} "
                    f"from c{len(have)-1} c{j}")
        have.append((b, s))

    body = ""
    for i, c in enumerate(ctes):
        body += (f"c{i} as (\n{c}\n)" if i == 0 else f",\nc{i} as (\n{c}\n)")

    joins2 = "".join(
        f" left join eff e_{b}_{s} on e_{b}_{s}.batter=f.batter and e_{b}_{s}.pitcher=f.pitcher "
        f"and e_{b}_{s}.b={b} and e_{b}_{s}.s={s}" for b, s in STATES)
    k_terms = " + ".join(f"coalesce(r_{b}_2*e_{b}_2.a_strike,0)" for b in range(4))
    bb_terms = " + ".join(f"coalesce(r_3_{s}*e_3_{s}.a_ball,0)" for s in range(3))
    out = f"""create or replace temp table proj as
with {body},
f as (select * from c{len(ctes)-1})
select f.batter, f.pitcher,
  {k_terms} as p_K,
  {bb_terms} as p_BB,
  {" + ".join(f"coalesce(r_{b}_{s}*e_{b}_{s}.a_gb,0)"  for b,s in STATES)} as p_GB,
  {" + ".join(f"coalesce(r_{b}_{s}*e_{b}_{s}.a_air,0)" for b,s in STATES)} as p_AIR,
  {" + ".join(f"coalesce(r_{b}_{s}*e_{b}_{s}.a_hit,0)" for b,s in STATES)} as p_HIT,
  {" + ".join(f"coalesce(r_{b}_{s}*e_{b}_{s}.a_hr,0)"  for b,s in STATES)} as p_HR
from f{joins2};"""
    return "\n".join(parts) + "\n" + out


con = duckdb.connect('/srv/mlb/warehouse.duckdb', read_only=True)
con.sql("SET memory_limit='4GB'")
con.sql("SET threads=4")
con.sql("SET temp_directory='/srv/mlb/tmp'")

res = {}
t = time.time()
for s_ in SETUP.split(';'):
    if s_.strip():
        con.sql(s_)
res['components_s'] = round(time.time() - t, 2)

nb = con.sql("select count(*) from qual_bat").fetchone()[0]
npi = con.sql("select count(*) from qual_pit").fetchone()[0]
res['qualified_batters'] = nb
res['qualified_pitchers'] = npi
res['matchup_universe'] = nb * npi

t = time.time()
con.sql(CONV)
res['convolution_s'] = round(time.time() - t, 2)
res['pp_rows'] = con.sql("select count(*) from pp").fetchone()[0]
res['arsenal_mix_sums_to_1'] = con.sql("select round(min(t),4), round(max(t),4) from (select sum(p_mix) t from arsenal group by pitcher,stand,b,s)").fetchone()
res['pp_row_sums_to_1'] = con.sql("select round(min(t),4), round(max(t),4) from (select p_ball+p_strike+p_foul+p_gb+p_air+p_hit+p_hr t from pp)").fetchone()

t = time.time()
for s_ in chain_sql().split(';'):
    if s_.strip():
        con.sql(s_)
res['chain_solve_s'] = round(time.time() - t, 2)
res['projections'] = con.sql("select count(*) from proj").fetchone()[0]


def hwm():
    for l in open('/proc/self/status'):
        if l.startswith('VmHWM'):
            return round(int(l.split()[1]) / 1048576, 2)


res['peak_rss_gib'] = hwm()
res['prob_sum_min_max'] = con.sql(
    "select round(min(t),4), round(max(t),4) from "
    "(select p_K+p_BB+p_GB+p_AIR+p_HIT+p_HR t from proj)").fetchone()
print(json.dumps(res, indent=1))

print("\n-- projected league-average PA outcome mix (%) --")
print(con.sql("""select round(avg(p_K)*100,1) K, round(avg(p_BB)*100,1) BB,
  round(avg(p_GB)*100,1) GB, round(avg(p_AIR)*100,1) AIR,
  round(avg(p_HIT)*100,1) HIT, round(avg(p_HR)*100,1) HR from proj""").fetchall())

print("\n-- actual 2026 PA outcome mix (%) --")
print(con.sql("""
with pa as (select *, row_number() over (partition by game_pk,at_bat_number order by pitch_number desc) rn
            from di.stg_pitch where game_year=2026)
select round(100.0*count(*) filter (where events='Strikeout')/count(*),1) K,
       round(100.0*count(*) filter (where events in ('Walk','Intent Walk'))/count(*),1) BB,
       round(100.0*count(*) filter (where events in ('Groundout','GIDP','Forceout','Double Play','Bunt Groundout'))/count(*),1) GB,
       round(100.0*count(*) filter (where events in ('Flyout','Pop Out','Sac Fly','Lineout','Bunt Pop Out','Bunt Lineout'))/count(*),1) AIR,
       round(100.0*count(*) filter (where events in ('Single','Double','Triple'))/count(*),1) HIT,
       round(100.0*count(*) filter (where events='Home Run')/count(*),1) HR
from pa where rn=1""").fetchall())
