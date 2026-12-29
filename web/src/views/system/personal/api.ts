import { request } from '/@/utils/service';

export function GetUserInfo(query: Record<string, any> = {}) {
	return request({
		url: '/api/system/user/user_info/',
		method: 'get',
		params: query,
	});
}

export function updateUserInfo(data: Record<string, any>) {
	return request({
		url: '/api/system/user/update_user_info/',
		method: 'put',
		data,
	});
}

export function UpdatePassword(data: Record<string, any>) {
	return request({
		url: '/api/system/user/change_password/',
		method: 'put',
		data,
	});
}

/**
 * Scoped self-avatar upload endpoint (replaces generic FileList upload).
 */
export function uploadAvatar(data: FormData) {
	return request({
		url: '/api/system/user/upload_avatar/',
		method: 'post',
		data,
		headers: {
			'Content-Type': 'multipart/form-data',
		},
	});
}
