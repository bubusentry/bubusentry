import type { ConfigHealthDomain, ConfigHealthIssue } from '/@/api/bubusentry/pipeline';

type TranslateFn = (key: string, params?: Record<string, any>) => string;

export interface ConfigHealthAction {
	labelKey: string;
	path: string;
	query?: Record<string, string>;
}

export function resolveConfigHealthAction(
	issue: ConfigHealthIssue,
	opts: { canConfigure: boolean; isPlatformSuperuser?: boolean }
): ConfigHealthAction | null {
	if (issue.code === 'identity_binding_missing') {
		if (issue.details?.includes_current_user) {
			return {
				labelKey: 'message.bubu.configHealth.bindSelfBtn',
				path: '/bubusentry/notifications',
				query: { tab: 'prefs' },
			};
		}
		if (opts.isPlatformSuperuser) {
			return {
				labelKey: 'message.bubu.configHealth.identitySyncBtn',
				path: '/system/identity',
			};
		}
		return null;
	}
	if (!opts.canConfigure || !issue.route_path) return null;
	return {
		labelKey: 'message.bubu.configHealth.fixBtn',
		path: issue.route_path,
		query: issue.route_query && Object.keys(issue.route_query).length > 0 ? issue.route_query : undefined,
	};
}

export function configHealthDomainLabel(t: TranslateFn, domain: ConfigHealthDomain): string {
	switch (domain) {
		case 'routing':
			return t('message.bubu.configHealth.domainRouting');
		case 'oncall':
			return t('message.bubu.configHealth.domainOncall');
		case 'notifications':
			return t('message.bubu.configHealth.domainNotifications');
		case 'integrations':
			return t('message.bubu.configHealth.domainIntegrations');
		default:
			return domain;
	}
}

export function configHealthSeverityLabel(t: TranslateFn, severity: string): string {
	return severity === 'critical'
		? t('message.bubu.configHealth.severityCritical')
		: t('message.bubu.configHealth.severityWarning');
}

export function configHealthProviderLabel(t: TranslateFn, provider: string, fallbackLabel?: string): string {
	const keyMap: Record<string, string> = {
		feishu: 'message.bubu.configHealth.providerFeishu',
		wecom: 'message.bubu.configHealth.providerWecom',
		dingtalk: 'message.bubu.configHealth.providerDingtalk',
		slack: 'message.bubu.configHealth.providerSlack',
	};
	const k = keyMap[String(provider || '').toLowerCase()];
	if (k) return t(k);
	return fallbackLabel || provider || '';
}

export function configHealthCheckLabel(t: TranslateFn, checkKey: string): string {
	const keyMap: Record<string, string> = {
		routing: 'message.bubu.configHealth.checkRouting',
		escalation: 'message.bubu.configHealth.checkEscalation',
		oncall: 'message.bubu.configHealth.checkOncall',
		identity: 'message.bubu.configHealth.checkIdentity',
		gateway: 'message.bubu.configHealth.checkGateway',
		integration: 'message.bubu.configHealth.checkIntegration',
	};
	const k = keyMap[checkKey];
	return k ? t(k) : checkKey;
}

export function configHealthGatewayStatusLabel(t: TranslateFn, status: string): string {
	switch (status) {
		case 'heartbeat_timeout':
			return t('message.bubu.configHealth.gwStatusHeartbeatTimeout');
		case 'connecting':
			return t('message.bubu.configHealth.gwStatusConnecting');
		case 'reconnecting':
			return t('message.bubu.configHealth.gwStatusReconnecting');
		case 'error':
			return t('message.bubu.configHealth.gwStatusError');
		case 'offline':
		default:
			return t('message.bubu.configHealth.gwStatusOffline');
	}
}

export function formatConfigHealthIssue(t: TranslateFn, issue: ConfigHealthIssue): string {
	const d = issue.details || {};
	const sep = t('message.bubu.configHealth.listSeparator');
	const name = issue.resource_name || `#${issue.resource_id}`;
	const formatSteps = () => {
		const orders = Array.isArray(d.step_orders) ? d.step_orders : [];
		return orders.map((o: any) => t('message.bubu.configHealth.stepPrefix', { order: o })).join(sep);
	};
	const joinList = (items: any) => (Array.isArray(items) ? items.filter(Boolean).join(sep) : '');

	switch (issue.code) {
		case 'routing_dead_escalation_policy':
			return t('message.bubu.configHealth.issueRoutingDeadEscalationPolicy', { name });
		case 'routing_dead_schedule':
			return t('message.bubu.configHealth.issueRoutingDeadSchedule', { name });
		case 'routing_empty_target':
			return t('message.bubu.configHealth.issueRoutingEmptyTarget', { name });
		case 'routing_dead_channel':
			return t('message.bubu.configHealth.issueRoutingDeadChannel', {
				name,
				count: d.invalid_channel_count ?? 1,
				channels: joinList(d.invalid_channel_names),
			});
		case 'routing_no_notify_channel':
			return t('message.bubu.configHealth.issueRoutingNoNotifyChannel', { name });
		case 'routing_dead_warroom_channel':
			return t('message.bubu.configHealth.issueRoutingDeadWarroomChannel', { name });
		case 'escalation_no_steps':
			return t('message.bubu.configHealth.issueEscalationNoSteps', { name });
		case 'escalation_step_dead_schedule':
			return t('message.bubu.configHealth.issueEscalationStepDeadSchedule', {
				name,
				steps: formatSteps(),
			});
		case 'escalation_step_empty_target':
			return t('message.bubu.configHealth.issueEscalationStepEmptyTarget', {
				name,
				steps: formatSteps(),
			});
		case 'escalation_step_dead_channel':
			return t('message.bubu.configHealth.issueEscalationStepDeadChannel', {
				name,
				steps: formatSteps(),
				count: d.invalid_channel_count ?? 1,
			});
		case 'escalation_step_no_channel':
			return t('message.bubu.configHealth.issueEscalationStepNoChannel', {
				name,
				steps: formatSteps(),
			});
		case 'oncall_coverage_gap':
			return t('message.bubu.configHealth.issueOncallCoverageGap', {
				name,
				days: d.window_days ?? 7,
				hours: d.gap_hours ?? 0,
				dates: joinList(d.gap_dates),
			});
		case 'oncall_inactive_member':
			return t('message.bubu.configHealth.issueOncallInactiveMember', {
				name,
				count: d.inactive_count ?? 1,
				users: joinList(d.inactive_users),
			});
		case 'oncall_dead_channel':
			return t('message.bubu.configHealth.issueOncallDeadChannel', {
				name,
				count: d.invalid_channel_count ?? 1,
				channels: joinList(d.invalid_channel_names),
			});
		case 'identity_binding_missing':
			return t('message.bubu.configHealth.issueIdentityBindingMissing', {
				name,
				total: d.total_target_users ?? 0,
				missing: d.missing_count ?? 0,
				provider: configHealthProviderLabel(t, String(d.provider || ''), String(d.provider_label || '')),
				users: joinList(d.missing_users),
			});
		case 'gateway_offline':
			return t('message.bubu.configHealth.issueGatewayOffline', {
				name,
				status: configHealthGatewayStatusLabel(t, String(d.gateway_status || 'offline')),
			});
		case 'integration_recent_failures':
			return t('message.bubu.configHealth.issueIntegrationRecentFailures', {
				name,
				hours: d.window_hours ?? 24,
				count: d.failed_count_24h ?? 0,
			});
		case 'integration_task_recovery_failures':
			return t('message.bubu.configHealth.issueIntegrationTaskRecoveryFailures', {
				name,
				hours: d.window_hours ?? 24,
				count: d.failed_count_24h ?? 0,
			});
		default:
			return issue.message || name;
	}
}
