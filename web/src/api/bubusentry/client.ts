import axios, { AxiosInstance, InternalAxiosRequestConfig } from 'axios';
import { ElMessage } from 'element-plus';
import { Local, Session } from '/@/utils/storage';
import { getBaseURL } from '/@/utils/baseUrl';

export const WORKSPACE_STORAGE_KEY = 'bubusentry_active_workspace_id';

const recentErrorTimestamps = new Map<string, number>();
const ERROR_DEDUP_MS = 1500;

function showDedupError(message: string) {
	const now = Date.now();
	const last = recentErrorTimestamps.get(message) || 0;
	if (now - last < ERROR_DEDUP_MS) return;
	recentErrorTimestamps.set(message, now);
	if (recentErrorTimestamps.size > 30) {
		for (const [k, ts] of recentErrorTimestamps.entries()) {
			if (now - ts >= ERROR_DEDUP_MS) recentErrorTimestamps.delete(k);
		}
	}
	ElMessage.error({ message, grouping: true });
}

const bubuClient: AxiosInstance = axios.create({
	baseURL: getBaseURL(),
	timeout: 20000,
	headers: {
		'Content-Type': 'application/json;charset=utf-8',
	},
});

bubuClient.interceptors.request.use(
	(config: InternalAxiosRequestConfig) => {
		const token = Session.get('token');
		if (token) {
			config.headers.Authorization = `JWT ${token}`;
		}
		const workspaceId = Local.get(WORKSPACE_STORAGE_KEY);
		if (workspaceId && !config.headers['X-Workspace-Id']) {
			config.headers['X-Workspace-Id'] = String(workspaceId);
		}
		return config;
	},
	(error) => Promise.reject(error)
);

bubuClient.interceptors.response.use(
	(response) => response.data,
	(error) => {
		if ((error?.config as any)?.silentError) {
			return Promise.reject(error);
		}
		const data = error?.response?.data;
		let message = '请求失败，请检查网络或参数';
		if (typeof data === 'string') {
			message = data;
		} else if (data?.detail) {
			message = String(data.detail);
		} else if (data && typeof data === 'object') {
			const firstKey = Object.keys(data)[0];
			const val = data[firstKey];
			message = `${firstKey}: ${Array.isArray(val) ? val.join('; ') : JSON.stringify(val)}`;
		}
		showDedupError(message);
		return Promise.reject(error);
	}
);

export const publicBubuClient: AxiosInstance = axios.create({
	baseURL: getBaseURL(),
	timeout: 20000,
	headers: {
		'Content-Type': 'application/json;charset=utf-8',
	},
});

export default bubuClient;
