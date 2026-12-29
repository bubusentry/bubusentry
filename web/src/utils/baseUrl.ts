/**
 * Resolve REST API base URL using VITE_API_URL or current browser Origin.
 */
export const getBaseURL = function (url: null | string = null, isHost: null | boolean = null) {
	let baseURL = import.meta.env.VITE_API_URL as any;
	if (isHost && !baseURL.startsWith('http')) {
		baseURL = window.location.protocol + '//' + window.location.host + baseURL;
	}
	if (url) {
		const regex = /^(http|https):\/\//;
		if (regex.test(url)) {
			return url;
		}
		return baseURL.replace(/\/$/, '') + '/' + url.replace(/^\//, '');
	}
	if (!baseURL.endsWith('/')) {
		baseURL += '/';
	}
	return baseURL;
};

export const getWsBaseURL = function () {
	let baseURL = import.meta.env.VITE_API_URL as any;
	let param = baseURL.split('/')[3] || '';
	if (param !== '' || baseURL.startsWith('/')) {
		baseURL =
			(location.protocol === 'https:' ? 'wss://' : 'ws://') +
			location.hostname +
			(location.port ? ':' : '') +
			location.port +
			baseURL;
	}
	if (!baseURL.endsWith('/')) {
		baseURL += '/';
	}
	if (baseURL.startsWith('http')) {
		baseURL = baseURL.replace('http', 'ws');
	}
	return baseURL;
};
