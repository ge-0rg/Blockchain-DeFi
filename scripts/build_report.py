"""Build compact LaTeX tables from the saved numerical results."""
from pathlib import Path
import pandas as pd
R=Path(__file__).resolve().parents[1]
m=pd.read_csv(R/'results/metrics.csv').set_index('strategy')
s=pd.read_csv(R/'results/sensitivity.csv')
labels={'fixed':'Фиксированный $\\tau$', 'adaptive':'Адаптивная ширина', 'cost_aware':'Ширина + фильтр', 'passive_v3':'Пассивный V3', 'hodl':'Хранение 50/50', 'v2_model':'Модель V2'}
def table(header, rows, cols):
 return '\\begin{center}\\small\\begin{tabular}{'+cols+'}\\toprule\n'+header+' \\\\\\midrule\n'+'\n'.join(' & '.join(row)+' \\\\' for row in rows)+'\n\\bottomrule\\end{tabular}\\end{center}\n'
rows=[]
for n in labels:
 r=m.loc[n]; rows.append([labels[n],f'{r.pnl:.2f}',f'{r.return_pct:.2f}',f'{r.annualized_pct:.2f}',f'{r.sharpe_zero_rf:.2f}',f'{r.max_drawdown_pct:.2f}'])
(R/'report/performance.tex').write_text(table('Стратегия & Прибыль & Доход,\\% & За год,\\% & Sharpe & Просадка,\\%',rows,'lrrrrr'))
rows=[]
for n in ('fixed','adaptive','cost_aware'):
 r=m.loc[n];rows.append([labels[n],f'{r.fees_quote:.2f}',f'{r.gas:.0f}',f'{r.swap_cost:.2f}',f'{int(r.resets)}',f'{r.turnover:.2f}',f'{r.in_range_pct:.1f}'])
(R/'report/operations.tex').write_text(table('Стратегия & Комиссии & Gas & Обмены & Reset & Оборот & Внутри,\\%',rows,'lrrrrrr'))
rows=[]
for scenario,label in [('low_cost','Низкие расходы'),('base','Базовые'),('high_cost','Высокие'),('fees_minus_25pct','Комиссии LP $-25\\%$')]:
 sub=s[s.scenario==scenario].set_index('strategy'); rows.append([label]+[f'{sub.loc[n,"return_pct"]:.2f}' for n in ('fixed','adaptive','cost_aware')])
(R/'report/sensitivity.tex').write_text(table('Сценарий & Фиксированный & Адаптивный & С фильтром',rows,'lrrr'))
