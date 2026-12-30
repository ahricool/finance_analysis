<script setup lang="ts">
import { computed } from 'vue';
import SortableTableHeader from '@/components/stocks/SortableTableHeader.vue';
import BilingualLabel from '@/components/app/BilingualLabel.vue';
import { useTableSort, sortField } from '@/composables/useTableSort';
import { identity, num, pct, tone } from '@/types/styleRatios';
import type { RotationAsset, Rotation } from '@/types/styleRotation';
import { issue, migration, signed, weight, type ComponentRow } from '@/utils/styleRotation';
const props = defineProps<{
  data: Rotation;
  assets: RotationAsset[];
  index: number;
  rows: ComponentRow[];
  active?: string;
  focus?: RotationAsset;
  breakdown: boolean;
}>();
defineEmits<{ select: [code: string]; open: [key: string]; tab: [value: boolean] }>();
const assetCols = [
  ['name', 'rrgAsset'],
  ['category', 'rrgCategory'],
  ['zone', 'rrgZone'],
  ['previous', 'rrgPrevious'],
  ['duration', 'rrgDays'],
  ['x', 'rrgX'],
  ['y', 'rrgY'],
  ['dx', 'rrgDx'],
  ['dy', 'rrgDy'],
  ['own', 'rrgReturn'],
  ['base', 'rrgBase'],
  ['excess', 'rrgExcess'],
  ['issue', 'rrgIssue'],
];
const riskCols = [
  ['name', 'riskPair'],
  ['direction', 'riskSign'],
  ['change20', 'ratioShort'],
  ['change60', 'ratioLong'],
  ['weight', 'riskWeight'],
  ['effective', 'riskEffective'],
  ['score', 'riskItem'],
  ['contribution', 'riskImpact'],
  ['delta5', 'riskDelta'],
  ['diff', 'riskChange'],
  ['reason', 'rrgIssue'],
];
const points = computed(() =>
  props.assets.map((a) => {
    const i = props.index;
    return {
      code: a.leg.code,
      name: identity(a.leg),
      category: a.category,
      zone: a.zone[i],
      previous: a.previous[i],
      duration: a.duration[i],
      x: a.x[i],
      y: a.y[i],
      dx: a.dx[i],
      dy: a.dy[i],
      own: a.own[i],
      base: props.data.risk.benchmark20[i],
      excess: a.excess[i],
      issue: issue(a, i),
      move: migration(a, i),
    };
  }),
);
const assetsSort = useTableSort(
  () => points.value,
  (row, k) => {
    if (k === 'zone' || k === 'previous')
      return row[k] ? ['leading', 'improving', 'weakening', 'lagging', 'boundary'].indexOf(row[k]) : null;
    return sortField(row, k);
  },
);
const riskSort = useTableSort(() => props.rows, sortField);
</script>
<template>
  <section class="min-w-0 rounded-xl border bg-card">
    <div class="flex flex-wrap items-center gap-4 px-4 py-3 text-sm font-semibold">
      <button
        v-for="(label, i) in ['象限明细', '评分拆解']"
        :key="label"
        class="aria-pressed:text-brand"
        :aria-pressed="breakdown === !!i"
        @click="$emit('tab', !!i)"
      >
        {{ label }}
      </button>
      <span class="text-xs font-normal text-muted-foreground">{{ data.sessions[index] }} ·
        {{
          breakdown ? (riskSort.sortKey ? '' : '默认按绝对贡献排序 · ') + '点组合查看同日比值' : '点标的定位图中位置'
        }}</span>
    </div>
    <div
      :key="String(breakdown)"
      class="overflow-x-auto scroll-pl-36"
    >
      <table
        v-if="!breakdown"
        aria-label="象限明细"
        class="w-full whitespace-nowrap text-left text-xs tabular-nums"
      >
        <thead>
          <tr>
            <SortableTableHeader
              v-for="[key, label] in assetCols"
              :key="key"
              :label="label"
              v-bind="assetsSort.header(key)"
              class="px-2"
            />
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="a in assetsSort.sorted"
            :key="a.code"
            :class="{ 'bg-brand/10 text-brand': focus?.leg.code === a.code }"
            class="cursor-pointer border-t hover:bg-muted"
            @click="$emit('select', a.code)"
          >
            <td>
              <button class="text-left font-medium">
                {{ a.name }}
              </button>
            </td>
            <td>
              <BilingualLabel
                :enum-value="'rrg_' + a.category"
                compact
              />
            </td>
            <td>
              <span
                v-if="a.move"
                class="font-semibold"
              >{{ a.move }}</span><BilingualLabel
                v-else-if="a.zone"
                :enum-value="'rrg_' + a.zone"
                compact
              /><span v-else>—</span>
            </td>
            <td>
              <BilingualLabel
                v-if="a.previous"
                :enum-value="'rrg_' + a.previous"
                compact
              /><span v-else>—</span>
            </td>
            <td>{{ a.duration ?? '—' }}</td>
            <td
              v-for="k in ['x', 'y', 'dx', 'dy'] as const"
              :key="k"
            >
              {{ num(a[k], 3) }}
            </td>
            <td
              v-for="k in ['own', 'base', 'excess'] as const"
              :key="k"
              :class="tone(a[k])"
            >
              {{ pct(a[k], k === 'excess' ? ' pp' : '%') }}
            </td>
            <td>{{ a.issue || '—' }}</td>
          </tr>
        </tbody>
      </table>
      <table
        v-else
        aria-label="评分拆解"
        class="w-full whitespace-nowrap text-left text-xs tabular-nums"
      >
        <thead>
          <tr>
            <SortableTableHeader
              v-for="[key, label] in riskCols"
              :key="key"
              :label="label"
              v-bind="riskSort.header(key)"
              class="px-2"
            />
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="row in riskSort.sorted"
            :key="row.pairKey"
            :class="{
              'bg-brand/10 text-brand':
                active === row.pairKey || (!active && focus && row.signals.includes(focus.leg.code)),
            }"
            class="border-t"
          >
            <td>
              <button
                class="text-left font-semibold hover:text-brand"
                @click="$emit('open', row.pairKey)"
              >
                {{ row.name }} ↗
              </button>
              <p
                v-for="(leg, i) in row.legs"
                :key="leg"
                class="mt-0.5 text-muted-foreground"
              >
                {{ i ? '分母' : '分子' }} {{ leg }}
              </p>
            </td>
            <td>{{ row.direction === 1 ? '↑ 上升' : '↓ 下降' }}</td>
            <td
              v-for="k in ['change20', 'change60'] as const"
              :key="k"
              :class="tone(row[k])"
            >
              {{ pct(row[k]) }}
            </td>
            <td>{{ weight(row.weight) }}</td>
            <td>{{ weight(row.effective) }}</td>
            <td>{{ num(row.score, 1) }}</td>
            <td
              v-for="k in ['contribution', 'delta5'] as const"
              :key="k"
              :class="tone(row[k])"
            >
              {{ signed(row[k]) }}
            </td>
            <td>{{ row.membership }} {{ pct(row.diff, ' pp') }}</td>
            <td>{{ row.reason || '—' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>
<style scoped>
td {
  padding: 0.7rem 0.5rem;
}
td:first-child,
th:first-child {
  position: sticky;
  left: 0;
  z-index: 1;
  background: hsl(var(--card));
  box-shadow: 1px 0 hsl(var(--border));
  white-space: normal;
  overflow-wrap: anywhere;
  min-width: 8.5rem;
  max-width: min(38vw, 18rem);
  padding-left: 0.75rem;
}
</style>
