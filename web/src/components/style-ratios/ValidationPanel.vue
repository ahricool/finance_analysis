<script setup lang="ts">
import { computed, ref } from 'vue';
import { Button } from '@/components/ui/button';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import AppDatePicker from '@/components/app/AppDatePicker.vue';
import SortableTableHeader from '@/components/stocks/SortableTableHeader.vue';
import { useTableSort, sortField } from '@/composables/useTableSort';
import {
  type HoldingPeriod,
  rangeStart,
  labels,
  pct,
  num,
  tone,
  identity,
  options,
  type Detail,
  type Performance,
  type Signal,
  type Metric,
} from '@/types/styleRatios';
import { exportExcel, type ExcelValue } from '@/utils/excelExport';
import { ratioLabels } from '@/utils/styleRatioLabels';
const props = defineProps<{ data: Detail; performance?: Performance; tab: string; start: string; range: string }>();
const emit = defineEmits<{ tab: [string]; start: [string]; focus: [string, string?]; error: [cause: unknown] }>();
const horizon = ref('20'),
  side = ref('A'),
  exporting = ref(false);
const tabs = ['信号记录', '轮动明细', '策略对比', '参数敏感性'];
const names = computed(() => ratioLabels(props.data.legs, props.data.rule));
const periods = useTableSort(
  () => [...(props.data.periods ?? [])].reverse(),
  (row, k) => (k === 'side' ? names.value.holding(row.side) : k === 'ongoing' ? periodStatus(row) : sortField(row, k)),
);
const periodCols = [
  ['side', '模拟持仓'],
  ['start', '开始日'],
  ['end', '结束 / 截止日'],
  ['days', '交易日'],
  ['total', '模拟收益'],
  ['opposite', '对侧收益'],
  ['excess', '超额 · 百分点'],
  ['drawdown', '最大回撤'],
  ['ongoing', '状态'],
];
function periodRow(p: HoldingPeriod) {
  return [
    names.value.holding(p.side),
    p.start,
    p.end,
    p.days,
    p.total,
    p.opposite,
    p.excess == null ? null : p.excess * 100,
    p.drawdown,
    periodStatus(p),
  ];
}
function periodStatus(p: HoldingPeriod) {
  return (p.ongoing ? '持有中' : '已结束') + (p.gap ? ' · 缺数' : '');
}
const isPeriod = computed(() => props.tab === '轮动明细');
const horizons = [20, 60, 120, 252];
const group = computed(() =>
  props.data.groups.find((g) => g.side === side.value && g.horizon === Number(horizon.value)),
);
const events = useTableSort(
  () => [...props.data.events].reverse(),
  (e, k) => {
    if (k === 'action') return names.value.actions[e.action];
    return k.startsWith('out.') ? sortField(out(e), k.slice(4)) : sortField(e, k);
  },
);
const compare = useTableSort(() => props.performance?.rows || [], sortField);
const sensitivity = useTableSort(() => props.performance?.sensitivity || [], sortField);
const active = computed(() => (props.tab === '策略对比' ? compare : sensitivity));
const out = (e: Signal) => e.outcomes.find((o) => o.horizon === Number(horizon.value));
const eventCols = computed(() => [
  ['day', '信号日'],
  ['action', '模拟动作'],
  ['planned', '计划日'],
  ['executed', '执行日'],
  ['status', '状态'],
  ['ratio', '比值'],
  ['lower', '下轨'],
  ['upper', '上轨'],
  ['reason', '原因'],
  ['out.end', '到期日'],
  ['out.a', names.value.a + '收益'],
  ['out.b', names.value.b + '收益'],
  ['out.excess', '超额 · 百分点'],
  ['out.status', '验证'],
]);
const metricCols = computed(() => [
  ...(props.tab === '参数敏感性' ? [['parameter', '阈值']] : []),
  ['rule', '方案'],
  ['total', '累计'],
  ['annual', '年化'],
  ['drawdown', '最大回撤'],
  ['peak', '回撤起点'],
  ['trough', '谷底'],
  ['delta', '年化差 · 百分点'],
  ['switches', '切换'],
  ['cycles', '完整轮次'],
  ['averageHold', '平均持有日'],
  ['buys', '定投笔数'],
  ['openCycle', '尾轮未闭合'],
  ['leadingPartial', '首轮不完整'],
  ['weights.0', '模拟权重 · 按' + names.value.a + '排序'],
]);
function metricRow(m: Metric) {
  return [
    ...(props.tab === '参数敏感性' ? [m.parameter] : []),
    names.value.plans[m.rule],
    m.total,
    m.annual,
    m.drawdown,
    m.peak,
    m.trough,
    m.delta == null ? null : m.delta * 100,
    m.switches,
    m.cycles,
    m.averageHold,
    m.buys,
    m.openCycle,
    m.leadingPartial,
    names.value.weights(m.weights),
  ];
}
const rangeEvents = computed(() => events.sorted.filter((e) => e.day >= rangeStart(props.data.target, props.range)));
async function download(limited = false) {
  exporting.value = true;
  try {
    const d = props.data,
      signal = props.tab === '信号记录';
    const meta = [
      '组合',
      '分子 ETF',
      '分母 ETF',
      '截止日',
      '口径',
      '查看规则',
      '版本',
      '比较起点',
      '信号范围',
      '连续确认日数',
      '停投线',
    ];
    const values = [
      d.config.name,
      ...d.legs.map(identity),
      d.target,
      'ETF 前复权 · 共同首日为 1 · 仅模拟' +
        (d.config.signals.join() === '159915.SZ,515080.SH'
          ? ' · 与场外联接基金 001593、161907 的起始时间、跟踪误差和费率不同'
          : ''),
      labels[d.rule],
      d.version,
      signal || isPeriod.value ? null : props.performance?.start,
      signal ? (limited ? props.range : '全部') : null,
      d.config.confirm,
      d.config.stop,
    ];
    const headers = isPeriod.value
      ? periodCols.map((c) => c[1])
      : signal
        ? [
            ...eventCols.value.slice(0, 9).map((c) => c[1]),
            ...horizons.flatMap((h) => eventCols.value.slice(9).map((c) => h + '日 ' + c[1])),
          ]
        : metricCols.value.map((c) => c[1]);
    const rows: ExcelValue[][] = isPeriod.value
      ? periods.sorted.map(periodRow)
      : signal
        ? (limited ? rangeEvents.value : events.sorted).map((e) => [
            e.day,
            names.value.actions[e.action],
            e.planned,
            e.executed,
            e.status,
            e.ratio,
            e.lower,
            e.upper,
            e.reason,
            ...horizons.flatMap((h) => {
              const o = e.outcomes.find((v) => v.horizon === h);
              return [o?.end, o?.a, o?.b, o?.excess == null ? null : o.excess * 100, o?.status];
            }),
          ])
        : active.value.sorted.map(metricRow);
    await exportExcel(
      '风格比值_' +
        d.key +
        '_' +
        d.rule +
        '_' +
        d.target +
        '_' +
        props.tab +
        (limited ? '_' + props.range : '') +
        '.xlsx',
      props.tab,
      [...meta, ...headers].map((label) => ({ label })),
      rows.map((r) => [...values, ...r]),
    );
  } catch (e) {
    emit('error', e);
  } finally {
    exporting.value = false;
  }
}
</script>
<template>
  <section class="min-w-0 space-y-3 rounded-xl border bg-card py-4 text-sm">
    <div class="flex flex-wrap items-center gap-2 px-4">
      <button
        v-for="v in tabs"
        :key="v"
        :aria-pressed="tab === v"
        class="border-b-2 px-1.5 py-2 font-medium"
        :class="tab === v ? 'border-brand text-brand' : 'border-transparent text-muted-foreground'"
        @click="emit('tab', v)"
      >
        {{ v }}
      </button>
      <Button
        v-if="tab === '信号记录' && range !== 'all'"
        variant="ghost"
        size="sm"
        :disabled="exporting || !rangeEvents.length"
        @click="download(true)"
      >
        导出近 {{ parseInt(range) }} 年
      </Button>
      <Button
        variant="outline"
        size="sm"
        class="ml-auto"
        :disabled="
          exporting || !(isPeriod ? periods.sorted : tab === '信号记录' ? events.sorted : active.sorted).length
        "
        @click="download()"
      >
        导出全部
      </Button>
    </div>
    <template v-if="tab === '信号记录'">
      <div class="flex flex-wrap items-center gap-3 px-4 text-xs">
        <FieldSelect
          v-model="side"
          class="w-44"
          :options="[
            { value: 'A', label: data.rule === 'staged' ? names.actions.start : names.actions.A },
            { value: 'B', label: names.actions.B },
          ]"
          aria-label="统计方向"
        />
        <FieldSelect
          v-model="horizon"
          class="w-28"
          :options="options(horizons.map(String)).map((o) => ({ ...o, label: o.label + ' 日' }))"
          aria-label="后续交易日"
        />
        <template v-if="group">
          <span>有效 {{ group.count }} 次</span><span>跑赢 {{ pct(group.winRate).replace('+', '') }}</span><span>平均超额 {{ pct(group.average, ' pp') }}</span><span>中位 {{ pct(group.median, ' pp') }}</span><span>最差 {{ pct(group.worst, ' pp') }}</span>
        </template>
      </div>
      <p class="px-4 text-xs text-muted-foreground">
        完整信号史共 {{ data.events.length }} 个阶段事件、{{ data.stats.cycles }} 个完整轮次<span
          v-if="data.rule === 'staged'"
        >、{{ data.stats.buys }} 笔定投</span>。方向筛选仅影响统计。下表保留完整信号史，点击日期定位。以实际执行收盘为基准，固定期限收益不扣费，超额为转入侧减对侧，pp
        表示百分点。未到期及缺数不入样本。
      </p>
      <div
        v-if="events.sorted.length"
        class="overflow-x-auto"
      >
        <table>
          <thead>
            <tr>
              <SortableTableHeader
                v-for="[k, l] in eventCols"
                :key="k"
                :label="l"
                v-bind="events.header(k)"
              />
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="e in events.sorted"
              :key="e.day"
            >
              <td>
                <button
                  class="text-brand underline"
                  @click="emit('focus', e.day)"
                >
                  {{ e.day }}
                </button>
              </td>
              <td>{{ names.actions[e.action] }}</td>
              <td>{{ e.planned || '—' }}</td>
              <td>{{ e.executed || '—' }}</td>
              <td>{{ e.status }}</td>
              <td>{{ num(e.ratio) }}</td>
              <td>{{ num(e.lower) }}</td>
              <td>{{ num(e.upper) }}</td>
              <td>{{ e.reason }}</td>
              <td>{{ out(e)?.end || '—' }}</td>
              <td :class="tone(out(e)?.a)">
                {{ pct(out(e)?.a) }}
              </td>
              <td :class="tone(out(e)?.b)">
                {{ pct(out(e)?.b) }}
              </td>
              <td :class="tone(out(e)?.excess)">
                {{ pct(out(e)?.excess, '') }}
              </td>
              <td>{{ out(e)?.status || '阶段事件' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p
        v-else
        class="px-4 text-muted-foreground"
      >
        暂无已确认切换
      </p>
    </template>
    <template v-else-if="isPeriod">
      <p class="px-4 text-xs leading-relaxed text-muted-foreground">
        点击持仓区间定位主图。按实际模拟成交日分段，换仓费计入新段，交易日按两端间隔计算。超额为含现金的模拟收益减同期对侧涨跌。初始配置无对侧，缺报价的区间不计算绩效。停投和减半不另起一段。
      </p>
      <div
        v-if="periods.sorted.length"
        class="overflow-x-auto"
      >
        <table aria-label="轮动明细">
          <thead>
            <tr>
              <SortableTableHeader
                v-for="[k, l] in periodCols"
                :key="k"
                :label="l"
                v-bind="periods.header(k)"
              />
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="item in periods.sorted"
              :key="item.start"
              class="cursor-pointer hover:bg-muted/50"
              @click="emit('focus', item.start, item.end)"
            >
              <td>
                <button
                  class="font-medium text-brand underline underline-offset-4"
                  :aria-label="'定位' + names.holding(item.side) + ' ' + item.start + ' 至 ' + item.end"
                  @click.stop="emit('focus', item.start, item.end)"
                >
                  {{ names.holding(item.side) }}
                </button>
              </td>
              <td>{{ item.start }}</td>
              <td>{{ item.end }}</td>
              <td>{{ item.days }}</td>
              <td :class="tone(item.total)">
                {{ pct(item.total) }}
              </td>
              <td :class="tone(item.opposite)">
                {{ pct(item.opposite) }}
              </td>
              <td :class="tone(item.excess)">
                {{ pct(item.excess, '') }}
              </td>
              <td :class="tone(item.drawdown)">
                {{ pct(item.drawdown) }}
              </td>
              <td>{{ periodStatus(item) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p
        v-else
        class="px-4 text-muted-foreground"
      >
        暂无可估值的持仓区间
      </p>
    </template>
    <template v-else>
      <div class="flex flex-wrap items-center gap-3 px-4 text-xs">
        <AppDatePicker
          class="w-44"
          placeholder="比较起点"
          min="2016-12-27"
          :max="data.target"
          :model-value="start"
          @update:model-value="emit('start', $event)"
        />
        <span v-if="performance?.start">{{ performance.start }} 至 {{ data.target }} · 暖机 {{ performance.warmup }} 日 · 从起点重新确认</span>
        <span v-if="performance?.start && Date.parse(data.target) - Date.parse(performance.start) < 365 * 86400000">短于一年，优先看累计收益</span>
        <span
          v-if="performance?.reason"
          class="text-destructive"
        >{{ performance.reason }}，可改选缺口之后的比较起点。</span>
      </div>
      <div
        v-if="active.sorted.length"
        class="overflow-x-auto"
      >
        <table>
          <thead>
            <tr>
              <SortableTableHeader
                v-for="[k, l] in metricCols"
                :key="k"
                :label="l"
                v-bind="active.header(k)"
              />
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="m in active.sorted"
              :key="m.rule + String(m.parameter)"
            >
              <td v-if="tab === '参数敏感性'">
                {{ num(m.parameter) }}
              </td>
              <td>{{ names.plans[m.rule] }}</td>
              <td
                v-for="k in ['total', 'annual', 'drawdown'] as const"
                :key="k"
                :class="tone(m[k])"
              >
                {{ pct(m[k]) }}
              </td>
              <td>{{ m.peak || '—' }}</td>
              <td>{{ m.trough || '—' }}</td>
              <td :class="tone(m.delta)">
                {{ pct(m.delta, '') }}
              </td>
              <td>{{ m.switches }}</td>
              <td>{{ m.cycles }}</td>
              <td>{{ num(m.averageHold, 1) }}</td>
              <td>{{ m.buys }}</td>
              <td>{{ m.openCycle ? '是' : '否' }}</td>
              <td>{{ m.leadingPartial ? '是' : '否' }}</td>
              <td>{{ names.weights(m.weights) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p
        v-else
        class="px-4 text-muted-foreground"
      >
        {{
          !performance
            ? '正在计算…'
            : tab === '参数敏感性'
              ? '复制双创组合设置固定线，或复制创业板 / 红利设置三条分批线后，可查看附近阈值。'
              : '没有可用比较区间'
        }}
      </p>
      <p class="px-4 text-xs leading-relaxed text-muted-foreground">
        同区间，初始各半买入持有为基准，分批从现金开始。单边
        0.05%，初配与期末估值免费，现金零息，允许碎份额。未模拟滑点、最小金额、税费或到账延迟。完整轮次从转入{{
          names.a
        }}至完全转入{{ names.b }}。年化按实际天数折算，年化差相对各半基准。样本少、窗口重叠和事后选参会影响结论。
      </p>
    </template>
  </section>
</template>
<style scoped>
table {
  width: 100%;
  white-space: nowrap;
  text-align: left;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
td {
  padding: 0.75rem 1rem;
}
tr {
  border-top: 1px solid hsl(var(--border));
}
</style>
