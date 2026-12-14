<script setup lang="ts">
import { RouterView, useRoute } from 'vue-router';
import ModuleLayout from '@/components/layout/ModuleLayout.vue';
import { strategyNavItems } from '@/config/mainNav';
const route = useRoute();
</script>

<template>
  <div class="page-shell">
    <ModuleLayout
      :items="strategyNavItems"
      :active-key="route.name === 'factor-library' ? 'factor-library' : route.name === 'performance' ? 'performance' : 'strategies'"
      label="策略页面导航"
    >
      <RouterView />
    </ModuleLayout>
  </div>
</template>
