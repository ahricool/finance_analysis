import { identity, labels, type Leg, type HoldingPeriod } from '@/types/styleRatios';

const exposure = (leg: Leg) => leg.styleName || identity(leg);

export function ratioLabels(legs: Leg[], rule: string) {
  const [a, b] = legs.map(exposure);
  const trend = rule === 'trend';
  const staged = rule === 'staged';
  const momentum = rule === 'momentum' || trend;
  const high = momentum ? a : b;
  const low = momentum ? b : a;
  const upper = trend ? '均线 × 102%' : rule === 'fixed' ? '上限' : 'P80';
  const lower = trend ? '均线 × 98%' : rule === 'fixed' ? '下限' : 'P20';
  const actions: Record<string, string> = {
    A: '转入' + a,
    B: '转入' + b,
    start: '开始定投' + a,
    stop: '停止定投',
    half: '减半' + a,
  };
  const holdings = { A: a, B: b, cash: '初始现金', equal: '初始各半' };
  const plans: Record<string, string> = { ...labels, hold_a: '单持' + a, hold_b: '单持' + b };
  const basis = trend ? '前 120 日均线' : rule === 'fixed' ? '个人固定线' : '前 252 日分位';
  return {
    a,
    b,
    upperTargetsNumerator: momentum,
    actions,
    plans,
    upper: staged ? '减半 / 回落线' : high + '切换线 · ' + upper,
    lower: staged ? a + '定投线' : low + '切换线 · ' + lower,
    explain: staged
      ? '低于下限启动 500 份' +
        a +
        '定投，高于停投线停投，高于上限减半，随后低于上限转入' +
        b +
        '。各步均须连续确认，未退出可能长期持有。'
      : basis + '。低于' + lower + '转入' + low + '，高于' + upper + '转入' + high + '。',
    holding: (side: HoldingPeriod['side']) => holdings[side],
    weights: (w?: number[] | null) =>
      w ? w.map((v, i) => [a, b, '现金'][i] + ' ' + (100 * v).toFixed(1) + '%').join(' · ') : '无可用估值',
  };
}
