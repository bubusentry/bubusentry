<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { ArrowRight, Calendar, Clock } from '@element-plus/icons-vue';
import type { MyShiftsResponse } from '/@/api/bubusentry/oncall';

const props = defineProps<{
	loading: boolean;
	shiftsData: MyShiftsResponse | null;
}>();

const emit = defineEmits<{
	(e: 'open-oncall'): void;
}>();

const { t } = useI18n();

const activeNowList = computed(() => props.shiftsData?.active_now ?? []);
const isActiveNow = computed(() => activeNowList.value.length > 0);
const upcomingShifts = computed(() => (props.shiftsData?.shifts ?? []).slice(0, 6));
const upcomingCount = computed(() => props.shiftsData?.summary?.upcoming_shift_count ?? upcomingShifts.value.length);
</script>

<template>
	<el-card shadow="never" class="home-panel-card" v-loading="loading">
		<template #header>
			<div class="panel-header">
				<span class="panel-title">{{ t('message.bubu.home.oncall.cardTitle') }}</span>
				<el-button link type="primary" size="small" @click="emit('open-oncall')">
					{{ t('message.bubu.home.oncall.openOncallBtn') }}
					<el-icon class="el-icon--right"><ArrowRight /></el-icon>
				</el-button>
			</div>
		</template>

		<!-- Live On-Call Status Banner -->
		<div class="duty-banner" :class="isActiveNow ? 'is-on-duty' : 'is-off-duty'">
			<div class="duty-status-row">
				<span class="duty-dot" />
				<div class="duty-text">
					<div class="duty-title">
						{{
							isActiveNow
								? t('message.bubu.home.oncall.activeNowTitle')
								: t('message.bubu.home.oncall.offDutyTitle')
						}}
					</div>
					<div class="duty-sub">
						{{
							isActiveNow
								? t('message.bubu.home.oncall.activeNowSub', { count: activeNowList.length })
								: t('message.bubu.home.oncall.offDutySub', { count: upcomingCount })
						}}
					</div>
				</div>
			</div>

			<div v-if="isActiveNow" class="active-schedules">
				<div v-for="item in activeNowList" :key="`${item.schedule_id}-${item.source}`" class="active-chip">
					<span class="active-chip-name">{{ item.schedule_name }}</span>
					<span v-if="item.team_name" class="active-chip-team">{{ item.team_name }}</span>
					<el-tag v-if="item.source === 'override'" size="small" type="warning" effect="plain">
						{{ t('message.bubu.home.oncall.overrideTag') }}
					</el-tag>
				</div>
			</div>
		</div>

		<!-- Upcoming Shifts -->
		<div class="upcoming-header">
			<span class="upcoming-title">
				<el-icon><Calendar /></el-icon>
				{{ t('message.bubu.home.oncall.upcomingTitle') }}
			</span>
			<el-button link size="small" @click="emit('open-oncall')">
				{{ t('message.bubu.home.oncall.requestOverrideBtn') }}
			</el-button>
		</div>

		<el-empty
			v-if="!loading && upcomingShifts.length === 0"
			:description="t('message.bubu.home.oncall.emptyShifts')"
			:image-size="56"
		/>

		<div v-else class="shift-list">
			<div
				v-for="(shift, idx) in upcomingShifts"
				:key="`${shift.schedule_id}-${shift.start_date}-${idx}`"
				class="shift-row"
				@click="emit('open-oncall')"
			>
				<div class="shift-top">
					<span class="shift-name">{{ shift.schedule_name }}</span>
					<div class="shift-tags">
						<el-tag
							size="small"
							:type="shift.role === 'primary' ? 'primary' : 'info'"
							effect="plain"
						>
							{{
								shift.role === 'primary'
									? t('message.bubu.home.oncall.primaryTag')
									: t('message.bubu.home.oncall.backupTag')
							}}
						</el-tag>
						<el-tag v-if="shift.is_override" size="small" type="warning" effect="plain">
							{{ t('message.bubu.home.oncall.overrideTag') }}
						</el-tag>
					</div>
				</div>
				<div class="shift-meta">
					<span class="shift-dates">
						<el-icon><Clock /></el-icon>
						{{ shift.start_date }} ~ {{ shift.end_date }}
					</span>
					<span class="shift-handoff">
						{{ t('message.bubu.home.oncall.handoffLabel', { hour: String(shift.handoff_hour).padStart(2, '0') }) }}
					</span>
				</div>
			</div>
		</div>
	</el-card>
</template>

<style scoped lang="scss">
.home-panel-card {
	border-radius: 10px;
	border: 1px solid var(--el-border-color-lighter);
}

.panel-header {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
}

.panel-title {
	font-size: 15px;
	font-weight: 600;
	color: var(--el-text-color-primary);
}

.duty-banner {
	padding: 14px;
	border-radius: 8px;
	margin-bottom: 16px;
	border: 1px solid var(--el-border-color-lighter);

	&.is-on-duty {
		background: var(--el-color-success-light-9);
		border-color: var(--el-color-success-light-5);

		.duty-dot {
			background: var(--el-color-success);
			box-shadow: 0 0 0 4px var(--el-color-success-light-7);
		}
	}

	&.is-off-duty {
		background: var(--el-fill-color-lighter);

		.duty-dot {
			background: var(--el-text-color-placeholder);
		}
	}
}

.duty-status-row {
	display: flex;
	align-items: center;
	gap: 12px;
}

.duty-dot {
	width: 10px;
	height: 10px;
	border-radius: 50%;
	flex-shrink: 0;
}

.duty-title {
	font-size: 14px;
	font-weight: 600;
	color: var(--el-text-color-primary);
}

.duty-sub {
	font-size: 12px;
	color: var(--el-text-color-secondary);
	margin-top: 2px;
}

.active-schedules {
	display: flex;
	flex-direction: column;
	gap: 6px;
	margin-top: 10px;
	padding-top: 10px;
	border-top: 1px dashed var(--el-color-success-light-5);
}

.active-chip {
	display: flex;
	align-items: center;
	gap: 8px;
	font-size: 12.5px;
}

.active-chip-name {
	font-weight: 600;
	color: var(--el-text-color-primary);
}

.active-chip-team {
	color: var(--el-text-color-secondary);
	font-size: 12px;
}

.upcoming-header {
	display: flex;
	align-items: center;
	justify-content: space-between;
	margin-bottom: 10px;
}

.upcoming-title {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	font-size: 13px;
	font-weight: 600;
	color: var(--el-text-color-regular);
}

.shift-list {
	display: flex;
	flex-direction: column;
	gap: 8px;
}

.shift-row {
	padding: 10px 12px;
	border-radius: 8px;
	border: 1px solid var(--el-border-color-lighter);
	background: var(--el-fill-color-blank);
	cursor: pointer;
	transition: border-color 0.15s ease;

	&:hover {
		border-color: var(--el-color-primary-light-5);
	}
}

.shift-top {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	margin-bottom: 6px;
}

.shift-name {
	font-size: 13px;
	font-weight: 600;
	color: var(--el-text-color-primary);
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}

.shift-tags {
	display: inline-flex;
	align-items: center;
	gap: 4px;
	flex-shrink: 0;
}

.shift-meta {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	font-size: 12px;
	color: var(--el-text-color-secondary);
}

.shift-dates {
	display: inline-flex;
	align-items: center;
	gap: 4px;
}
</style>
