<script setup lang="ts">
import { ref } from 'vue'
import MerchantContributionPanel from './MerchantContributionPanel.vue'
import type { Report } from '@/api/merchantAgent'

const props = defineProps<{ taskId: string; userId: string; shops: Report['shops'] }>()
const selected = ref(props.shops[0]?.shop_id ?? '')
</script>

<template>
  <section class="merchant-card" aria-label="经营诊断与复核">
    <h2>六店合成经营账本</h2>
    <fieldset>
      <legend>选择门店</legend>
      <button
        v-for="shop in shops"
        :key="shop.shop_id"
        type="button"
        :data-store-id="shop.shop_id"
        :aria-pressed="selected === shop.shop_id"
        @click="selected = shop.shop_id"
      >{{ shop.shop_name }} · {{ shop.shop_id }}</button>
    </fieldset>
    <MerchantContributionPanel
      v-if="selected"
      :task-id="taskId"
      :shop-id="selected"
      :user-id="userId"
    />
  </section>
</template>
