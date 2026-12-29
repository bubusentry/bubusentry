<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { Bell, DocumentChecked, Tickets, Warning } from '@element-plus/icons-vue';
import type { IncidentMySummary } from '/@/api/bubusentry/incident';
import type { ActionItemSummary } from '/@/api/bubusentry/insights';

export interface HomeAlertSummary {
	total: number;
	p0: number;
	p1: number;
	unhandled: number;
}

const props = defineProps<{
	mySummary: IncidentMySummary | null;
	alertSummary: HomeAlertSummary;
	actionSummary: ActionItemSummary | null;
}>();

const { t } = useI18n();
const router = useRouter();

const cards = computed(() => {
	const mineOpen = props.mySummary?.mine_open ?? 0;
	const mineTriggered = props.mySummary?.mine_triggered ?? 0;
	const teamOpen = props.mySummary?.my_teams_open ?? 0;
	const unclaimedOpen = props.mySummary?.unclaimed_open ?? 0;
	const allOpen = props.mySummary?.all_open ?? 0;
	const alertsTotal = props.alertSummary.total ?? 0;
	const alertsP0 = props.alertSummary.p0 ?? 0;
	const alertsP1 = props.alertSummary.p1 ?? 0;
	const alertsUnhandled = props.alertSummary.unhandled ?? 0;
	const actionOpen = (props.actionSummary?.open ?? 0) + (props.actionSummary?.in_progress ?? 0);
	const actionMineOpen = props.actionSummary?.mine_open ?? 0;
	const actionOverdue = props.actionSummary?.overdue ?? 0;

	return [
		{
			key: 'mine',
			icon: Tickets,
			label: t('message.bubu.home.kpi.myIncidentsLabel'),
			value: mineOpen,
			sub: t('message.bubu.home.kpi.myIncidentsSub', { triggered: mineTriggered, teamOpen }),
			tone: mineTriggered > 0 ? 'danger' : mineOpen > 0 ? 'warning' : 'success',
			route: { path: '/bubusentry/incidents', query: { scope: 'mine' } },
		},
		{
			key: 'unclaimed',
			icon: Warning,
			label: t('message.bubu.home.kpi.unclaimedLabel'),
			value: unclaimedOpen,
			sub: t('message.bubu.home.kpi.unclaimedSub', { allOpen }),
			tone: unclaimedOpen > 0 ? 'danger' : 'success',
			route: { path: '/bubusentry/incidents', query: { scope: 'unclaimed' } },
		},
		{
			key: 'alerts',
			icon: Bell,
			label: t('message.bubu.home.kpi.firingAlertsLabel'),
			value: alertsTotal,
			sub: t('message.bubu.home.kpi.firingAlertsSub', {
				p0: alertsP0,
				p1: alertsP1,
				unhandled: alertsUnhandled,
			}),
			tone: alertsP0 > 0 ? 'danger' : alertsP1 > 0 || alertsUnhandled > 0 ? 'warning' : 'primary',
			route: { path: '/bubusentry/alerts', query: { status: 'firing' } },
		},
		{
			key: 'actions',
			icon: DocumentChecked,
			label: t('message.bubu.home.kpi.actionItemsLabel'),
			value: actionOpen,
			sub: t('message.bubu.home.kpi.actionItemsSub', {
				mineOpen: actionMineOpen,
				overdue: actionOverdue,
			}),
			tone: actionOverdue > 0 ? 'danger' : actionOpen > 0 ? 'primary' : 'success',
			route: { path: '/bubusentry/postmortems', query: { tab: 'actions' } },
		},
	];
});
</script>

<template>
	<div class="kpi-strip">
		<div
			v-for="card in cards"
			:key="card.key"
			class="kpi-card"
			:class="`tone-${card.tone}`"
			role="button"
			tabindex="0"
			@click="router.push(card.route)"
			@keydown.enter="router.push(card.route)"
		>
			<div class="kpi-top">
				<span class="kpi-label">{{ card.label }}</span>
				<span class="kpi-icon-badge">
					<el-icon><component :is="card.icon" /></el-icon>
				</span>
			</div>
			<div class="kpi-value">{{ card.value }}</div>
			<div class="kpi-sub">{{ card.sub }}</div>
		</div>
	</div>
</template>

<style scoped lang="scss">
.kpi-strip {
	display: grid;
	grid-template-columns: repeat(4, minmax(0, 1fr));
	gap: 14px;
	margin-bottom: 16px;
}

.kpi-card {
	padding: 16px 18px;
	border-radius: 10px;
	background: var(--el-bg-color);
	border: 1px solid var(--el-border-color-lighter);
	cursor: pointer;
	transition: transform 0.16s ease, border-color 0.16s ease, box-shadow 0.16s ease;

	&:hover {
		transform: translateY(-2px);
		border-color: var(--el-color-primary-light-5);
		box-shadow: 0 4px 12px rgba(15, 23, 42, 0.06);
	}
}

.kpi-top {
	display: flex;
	align-items: center;
	justify-content: space-between;
	margin-bottom: 10px;
}

.kpi-label {
	font-size: 13px;
	font-weight: 500;
	color: var(--el-text-color-secondary);
}

.kpi-icon-badge {
	width: 30px;
	height: 30px;
	border-radius: 8px;
	display: inline-flex;
	align-items: center;
	justify-content: center;
	font-size: 16px;
	background: var(--el-fill-color-light);
	color: var(--el-color-primary);
}

.kpi-value {
	font-size: 28px;
	font-weight: 700;
	line-height: 1.15;
	color: var(--el-text-color-primary);
	margin-bottom: 6px;
	font-variant-numeric: tabular-nums;
}

.kpi-sub {
	font-size: 12px;
	color: var(--el-text-color-secondary);
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}

.tone-danger {
	.kpi-value {
		color: var(--el-color-danger);
	}
	.kpi-icon-badge {
		background: var(--el-color-danger-light-9);
		color: var(--el-color-danger);
	}
}

.tone-warning {
	.kpi-value {
		color: var(--el-color-warning-dark-2);
	}
	.kpi-icon-badge {
		background: var(--el-color-warning-light-9);
		color: var(--el-color-warning);
	}
}

.tone-success {
	.kpi-icon-badge {
		background: var(--el-color-success-light-9);
		color: var(--el-color-success);
	}
}

@media (max-width: 1100px) {
	.kpi-strip {
		grid-template-columns: repeat(2, minmax(0, 1fr));
	}
}

@media (max-width: 600px) {
	.kpi-strip {
		grid-template-columns: 1fr;
	}
}
</style>
