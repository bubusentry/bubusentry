<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { TopologyGraphItem } from '/@/api/bubusentry/incident';

defineProps<{
	graphs: TopologyGraphItem[];
	graphsLoading: boolean;
	activeGraphId: number | null;
	canHandle: boolean;
}>();

const emit = defineEmits<{
	(e: 'select', gid: number | null): void;
	(e: 'create-graph'): void;
	(e: 'edit-graph', g: TopologyGraphItem): void;
	(e: 'delete-graph', g: TopologyGraphItem): void;
}>();

const { t } = useI18n();
</script>

<template>
	<aside class="biz-sidebar" v-loading="graphsLoading">
		<div class="sidebar-head">
			<span class="sidebar-title">{{ t('message.bubu.topology.catalogTitle') }}</span>
			<el-button v-if="canHandle" size="small" type="primary" plain @click="emit('create-graph')">
				{{ t('message.bubu.topology.newGraphBtn') }}
			</el-button>
		</div>

		<!-- Pinned Global Cross-Business View -->
		<div
			class="biz-item global-item"
			:class="{ active: activeGraphId === null }"
			@click="emit('select', null)"
		>
			<div class="biz-item-top">
				<span class="biz-name">🌐 {{ t('message.bubu.topology.globalViewTitle') }}</span>
			</div>
			<div class="biz-meta">{{ t('message.bubu.topology.globalViewMeta') }}</div>
		</div>

		<div class="biz-divider">{{ t('message.bubu.topology.bizListDivider', { count: graphs.length }) }}</div>

		<div class="biz-list">
			<div
				v-for="g in graphs"
				:key="g.id"
				class="biz-item"
				:class="{ active: activeGraphId === g.id, inactive: !g.is_active }"
				@click="emit('select', g.id)"
				@dblclick="canHandle && emit('edit-graph', g)"
			>
				<div class="biz-item-top">
					<span class="biz-name" :title="g.name">{{ g.name }}</span>
					<el-tag v-if="g.firing_alert_count > 0" size="small" type="danger" effect="dark" round>
						{{ t('message.bubu.topology.firingBadge', { count: g.firing_alert_count }) }}
					</el-tag>
				</div>
				<div class="biz-item-sub">
					<div class="biz-tags">
						<el-tag v-if="g.business_domain" size="small" type="info" effect="plain">
							{{ g.business_domain }}
						</el-tag>
						<span class="biz-count">{{ t('message.bubu.topology.edgeCount', { count: g.edge_count }) }}</span>
						<span v-if="!g.is_active" class="biz-disabled">{{ t('message.bubu.domain.actions.disabled') }}</span>
					</div>
					<div v-if="canHandle" class="biz-ops" @click.stop>
						<el-button link size="small" type="primary" @click="emit('edit-graph', g)">
							{{ t('message.bubu.domain.actions.edit') }}
						</el-button>
						<el-button link size="small" type="danger" @click="emit('delete-graph', g)">
							{{ t('message.bubu.domain.actions.delete') }}
						</el-button>
					</div>
				</div>
			</div>
			<div v-if="graphs.length === 0" class="empty-biz">
				{{ t('message.bubu.topology.emptyBizHint') }}
			</div>
		</div>
	</aside>
</template>

<style scoped lang="scss">
.biz-sidebar {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 6px;
	padding: 12px;
	display: flex;
	flex-direction: column;
	gap: 8px;
}
.sidebar-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
}
.sidebar-title {
	font-size: 14px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.biz-divider {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	margin-top: 4px;
	padding-top: 8px;
	border-top: 1px solid var(--ah-border-subtle, #f1f5f9);
}
.biz-list {
	display: flex;
	flex-direction: column;
	gap: 6px;
	max-height: calc(100vh - 280px);
	overflow-y: auto;
}
.biz-item {
	padding: 9px 10px;
	border-radius: 6px;
	border: 1px solid var(--ah-border, #e5e7eb);
	cursor: pointer;
	transition: all 0.15s;
	background: var(--ah-surface, #ffffff);
	&:hover {
		border-color: var(--ah-tint-info-border, #93c5fd);
		background: var(--ah-surface-subtle, #f8fafc);
	}
	&.active {
		border-color: #3b82f6;
		background: var(--ah-tint-info-bg, #eff6ff);
	}
	&.inactive {
		opacity: 0.65;
	}
}
.biz-item-top {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 6px;
}
.biz-name {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.biz-meta {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	margin-top: 3px;
}
.biz-item-sub {
	display: flex;
	justify-content: space-between;
	align-items: center;
	margin-top: 6px;
	gap: 6px;
}
.biz-tags {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
}
.biz-count {
	font-size: 11px;
	color: var(--ah-ink-muted, #6b7280);
}
.biz-disabled {
	font-size: 11px;
	color: #dc2626;
}
.biz-ops {
	display: flex;
	gap: 2px;
	flex-shrink: 0;
}
.empty-biz {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	padding: 12px 6px;
	line-height: 1.6;
}
</style>
