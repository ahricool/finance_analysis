<script setup lang="ts">
import type { Rotation } from '@/types/styleRotation';
import { identity } from '@/types/styleRatios';
import { weight } from '@/utils/styleRotation';
defineProps<{ data: Rotation; day: string }>();
</script>
<template>
  <details class="rounded-xl border bg-card px-4 py-3 text-xs leading-6 text-muted-foreground">
    <summary class="cursor-pointer text-foreground">
      指标帮助与数据来源 · {{ data.meta.rrgVersion }} / {{ data.meta.riskVersion }}
    </summary>
    <p>同市场 ETF 已收盘前复权价格。按当前复权口径回看，历史修订会改变结果。休市不计，缺价、无效成交量不填补。</p>
    <p>
      统一基准下的单只 ETF · Q = ETF ÷ 基准，X = 100 × Q ÷ 前 60 日 Q 均值，Y = 100 × X ÷ 10 个交易日前 X。连续 71
      日才有完整点。Y 表示相对强度变化，绝对涨跌另列。任一轴距 100 不超过 1e−9
      为临界，只有相邻且非临界的有效点才记录迁移。FA 自定义坐标，非官方 JdK 数值。
    </p>
    <p>
      双腿比值的综合评分 · q = 分子 ÷ 分母，σ 为当日前 60 个 ln(qₜ/qₜ₋₁) 的样本标准差，下限 0.001。需连续 62 日。zₕ =
      方向 × ln(qₜ/qₜ₋ₕ) ÷ (σ × √h)，分项 = 50 + 50 × tanh((0.6 × z₂₀ + 0.4 × z₆₀) ÷ 2)。
    </p>
    <p>
      有效原权重之和 ≥ 70% 且至少 4 组时，有效权重 = 原权重 ÷ 覆盖率。综合分 = 50 + Σ 有效权重 × (分项 − 50)。5
      日推动为两端贡献之差，进出项缺席端按零贡献处理，任一端无总分则不归因。
    </p>
    <p>
      分界为 20 / 40 / 60 / 80，等于分界归右档。参数为研究初值，未经寻优。80 分不代表上涨概率
      80%，不能比较两市胜率或推断资金净流入。
    </p>
    <p v-if="data.meta.market === 'CN'">
      科技成长对红利三组合计 25%，持仓及分母重叠，不能作为三条独立证据。
    </p>
    <p v-else>
      等权与市值加权反映广度。高收益信用债与中期美债的比值也受利率和久期影响。其余未入分组合仅供研究。
    </p>
    <p
      v-for="c in data.components"
      :key="c.pairKey"
    >
      {{ data.pairs.find((p) => p.pairKey === c.pairKey)?.name }} · {{ c.direction > 0 ? '上升' : '下降' }}偏进攻 ·
      {{ weight(c.weight) }}
    </p>
    <p class="mt-2 break-all border-t pt-2">
      本次数据截止 {{ data.meta.target }} · 数据版本 {{ data.meta.dataVersion }}
    </p>
    <template v-if="day === data.meta.target">
      <p
        v-for="l in [data.meta.benchmark, ...data.assets.map((a) => a.leg)]"
        :key="l.code"
      >
        {{ identity(l) }} · {{ l.source || '暂无来源' }} · {{ l.first || '—' }} 至 {{ l.last || '—' }} ·
        {{ l.first ? '首日起缺 ' + l.gaps + ' 日' : '无有效日线' }}
      </p>
    </template>
  </details>
</template>
