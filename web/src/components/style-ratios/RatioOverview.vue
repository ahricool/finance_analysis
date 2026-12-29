<script setup lang="ts">
import { computed, ref } from 'vue';
import { Star } from 'lucide-vue-next';
import { Input } from '@/components/ui/input';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import StockLink from '@/components/stocks/StockLink.vue';
import SortableTableHeader from '@/components/stocks/SortableTableHeader.vue';
import BilingualLabel from '@/components/app/BilingualLabel.vue';
import { useTableSort, sortField } from '@/composables/useTableSort';
import { num, pct, tone, options, identity, type Card, type Value } from '@/types/styleRatios';
import { ratioLabels } from '@/utils/styleRatioLabels';
const props = defineProps<{ cards: Card[]; selected: string }>();
defineEmits<{ choose: [key: string]; favorite: [card: Card] }>();
const search = ref(''),
  category = ref('全部主题'),
  status = ref('全部状态'),
  stars = ref(false);
const categories = computed(() => options(['全部主题', ...new Set(props.cards.map((c) => c.config.category))]));
const state = (c: Card) => (c.issue ? '缺数' : c.current?.stage || '缺数');
const statuses = ['全部状态', '观察', '确认中', '待执行', '模拟持有', '缺数'];
const filtered = computed(() =>
  props.cards.filter(
    (c) =>
      (!stars.value || c.favorite) &&
      (category.value === '全部主题' || c.config.category === category.value) &&
      (status.value === '全部状态' || state(c) === status.value) &&
      [c.config.name, ...c.legs.map(identity)].join(' ').toLowerCase().includes(search.value.trim().toLowerCase()),
  ),
);
function nextAction(card: Card) {
  const direction = card.current?.direction;
  return direction && !card.issue ? ratioLabels(card.legs, card.rule).actions[direction] : null;
}
function position(card: Card) {
  const w = card.current?.weights;
  if (!w) return '—';
  const names = ratioLabels(card.legs, card.rule);
  if (w[0] && w[1]) return '初始各半';
  if (!w[0] && !w[1]) return '现金';
  return (w[0] ? names.a : names.b) + (w[2] ? ' + 现金' : '');
}
const sort = useTableSort(
  () => filtered.value,
  (c, k) => (k === 'next' ? nextAction(c) : k === 'stage' ? statuses.indexOf(state(c)) : sortField(c, k)),
);
const columns = [
  ['config.name', '组合'],
  ['current.ratio', '比值'],
  ['current.change20', '20 日'],
  ['current.rank1', '1 年位置'],
  ['current.rank3', '3 年'],
  ['current.rank5', '5 年'],
  ['current.lower', '下轨'],
  ['current.upper', '上轨'],
  ['stage', '状态与模拟持仓'],
  ['next', '下一观察动作'],
  ['current.progress', '确认'],
  ['actual', '数据日'],
];
function path(values: Value[]) {
  const vs = values.filter((v): v is number => v !== null);
  const min = Math.min(...vs),
    span = Math.max(...vs) - min || 1;
  return values
    .map((v, i) =>
      v === null ? '' : (i && values[i - 1] != null ? 'L' : 'M') + i * 1.45 + ',' + (26 - (24 * (v - min)) / span),
    )
    .join(' ');
}
</script>
<template>
  <section class="min-w-0 space-y-3 rounded-xl border bg-card py-4">
    <div class="flex flex-wrap items-center gap-3 px-4">
      <BilingualLabel
        class="mr-auto font-semibold"
        zh="组合总览"
        en="Relative strength"
      />
      <Input
        v-model="search"
        placeholder="搜索组合、名称、代码"
        class="w-48"
        aria-label="搜索组合"
      />
      <FieldSelect
        v-model="category"
        class="w-36"
        aria-label="主题"
        :options="categories"
      />
      <FieldSelect
        v-model="status"
        class="w-32"
        aria-label="状态"
        :options="options(statuses)"
      />
      <label class="text-sm"><input
        v-model="stars"
        type="checkbox"
      /> 仅收藏</label>
    </div>
    <div class="overflow-x-auto">
      <table class="w-full whitespace-nowrap text-left text-xs tabular-nums">
        <thead>
          <tr class="border-y bg-muted/40">
            <SortableTableHeader
              label="收藏"
              v-bind="sort.header('favorite')"
            />
            <SortableTableHeader
              v-for="[k, l] in columns"
              :key="k"
              :label="l"
              v-bind="sort.header(k)"
            />
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="c in sort.sorted"
            :key="c.key"
            :class="c.key === selected ? 'bg-brand/5' : ''"
            class="cursor-pointer border-b last:border-0 hover:bg-muted/50"
            tabindex="0"
            @click="$emit('choose', c.key)"
            @keydown.enter.self="$emit('choose', c.key)"
            @keydown.space.self.prevent="$emit('choose', c.key)"
          >
            <td>
              <button
                :aria-label="'收藏 ' + c.config.name"
                :aria-pressed="c.favorite"
                @click.stop="$emit('favorite', c)"
              >
                <Star
                  class="size-4"
                  :class="c.favorite ? 'fill-brand text-brand' : 'text-muted-foreground'"
                />
              </button>
            </td>
            <td>
              <div class="flex items-center justify-between gap-2">
                <strong>{{ c.config.name }}</strong><svg
                  width="88"
                  height="28"
                  aria-label="近 60 日"
                >
                  <path
                    :d="path(c.spark)"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="1.5"
                    class="text-brand"
                  />
                </svg>
              </div>
              <div class="flex flex-wrap gap-2 text-muted-foreground">
                <StockLink
                  v-for="l in c.legs"
                  :key="l.code"
                  :code="l.code"
                  :name="l.name"
                />
              </div>
            </td>
            <td>{{ num(c.current?.ratio) }}</td>
            <td :class="tone(c.current?.change20)">
              {{ pct(c.current?.change20) }}
            </td>
            <td
              v-for="n in ['rank1', 'rank3', 'rank5'] as const"
              :key="n"
            >
              {{ pct(c.current?.[n]).replace('+', '') }}
            </td>
            <td>{{ num(c.current?.lower) }}</td>
            <td>{{ num(c.current?.upper) }}</td>
            <td>
              {{ state(c) }}
              <div class="text-muted-foreground">
                {{ position(c) }}
              </div>
            </td>
            <td>{{ nextAction(c) || '—' }}</td>
            <td>{{ c.current?.progress ?? '—' }} / {{ c.config.confirm }}</td>
            <td>{{ c.actual || '—' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p
      v-if="!filtered.length"
      class="p-5 text-center text-sm text-muted-foreground"
    >
      没有匹配的组合
    </p>
  </section>
</template>
<style scoped>
td {
  padding: 0.65rem 1rem;
}
</style>
