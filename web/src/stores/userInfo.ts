import { defineStore } from 'pinia';
import { UserInfosStates, type UserInfosState } from './interface';
import { Session } from '/@/utils/storage';
import { request } from '../utils/service';
import { getBaseURL } from '../utils/baseUrl';
import defaultBubuAvatar from '/@/assets/brand/logo-mark-circle.png';

function createEmptyUserInfos(): UserInfosState {
	return {
		id: '',
		avatar: '',
		username: '',
		name: '',
		email: '',
		mobile: '',
		gender: '',
		pwd_change_count: null,
		is_superuser: false,
		dept_info: {
			dept_id: 0,
			dept_name: '',
		},
		role_info: [],
	};
}

/**
 * 用户信息（平台身份响应式单一来源：`userInfos.is_superuser`）
 */
export const useUserInfo = defineStore('userInfo', {
	state: (): UserInfosStates & { loaded: boolean } => ({
		userInfos: createEmptyUserInfos(),
		loaded: false,
	}),
	actions: {
		resetUserInfos() {
			this.userInfos = createEmptyUserInfos();
			this.loaded = false;
			Session.remove('userInfo');
		},
		async setPwdChangeCount(count: number) {
			this.userInfos.pwd_change_count = count;
		},
		async updateUserInfos(userInfos?: any) {
			if (!userInfos) {
				return this.getApiUserInfo();
			}
			this.userInfos.id = userInfos.id ?? '';
			this.userInfos.username = userInfos.name || userInfos.username || '';
			this.userInfos.avatar = (userInfos.avatar && getBaseURL(userInfos.avatar)) || defaultBubuAvatar;
			this.userInfos.name = userInfos.name || '';
			this.userInfos.email = userInfos.email || '';
			this.userInfos.mobile = userInfos.mobile || '';
			this.userInfos.gender = userInfos.gender ?? '';
			this.userInfos.dept_info = userInfos.dept_info || { dept_id: 0, dept_name: '' };
			this.userInfos.role_info = Array.isArray(userInfos.role_info) ? userInfos.role_info : [];
			this.userInfos.pwd_change_count = userInfos.pwd_change_count ?? null;
			this.userInfos.is_superuser = Boolean(userInfos.is_superuser);
			this.loaded = true;
			Session.set('userInfo', this.userInfos);
		},
		async setUserInfos() {
			const cached = Session.get('userInfo');
			if (cached && cached.id) {
				this.userInfos = {
					...createEmptyUserInfos(),
					...cached,
					is_superuser: Boolean(cached.is_superuser),
				};
				this.loaded = true;
				return this.userInfos;
			}
			return this.getApiUserInfo();
		},
		async getApiUserInfo() {
			try {
				const res: any = await request({
					url: '/api/system/user/user_info/',
					method: 'get',
				});
				const data = res?.data || {};
				this.userInfos.id = data.id ?? '';
				this.userInfos.username = data.name || data.username || '';
				this.userInfos.avatar = (data.avatar && getBaseURL(data.avatar)) || defaultBubuAvatar;
				this.userInfos.name = data.name || '';
				this.userInfos.email = data.email || '';
				this.userInfos.mobile = data.mobile || '';
				this.userInfos.gender = data.gender ?? '';
				this.userInfos.dept_info = data.dept_info || { dept_id: 0, dept_name: '' };
				this.userInfos.role_info = Array.isArray(data.role_info) ? data.role_info : [];
				this.userInfos.pwd_change_count = data.pwd_change_count ?? null;
				this.userInfos.is_superuser = Boolean(data.is_superuser);
				this.loaded = true;
				Session.set('userInfo', this.userInfos);
				return this.userInfos;
			} catch (err) {
				this.userInfos.is_superuser = false;
				this.loaded = false;
				throw err;
			}
		},
	},
});
