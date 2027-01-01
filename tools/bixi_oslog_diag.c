/*
 * bixi_oslog_diag.c — Sliding-window, noise-filtered, privacy-redacted os_log + read-only status-bar
 * observer for bixi (SM8750 / iOS 26.6.2 23G90).
 *
 * Built as /annibale/lib/libbixi-oslog.dylib and injected via /annibale/etc/inject.conf into:
 *   audiomxd, VoiceMemos, mediaserverd, corespeechd, CommCenter, systemstatusd, SpringBoard
 *
 * Stage 4.9 improvements over Stage 4.8:
 *   1. Noise denylist applied BEFORE error/fault passthrough (drops HID/CFPlugIn/HALS_UCPlugIn/
 *      Detector/BoardServices chatter that previously exhausted VoiceMemos & audiomxd quotas).
 *   2. Sliding 5-second rate window instead of permanent lifetime cap so late user actions
 *      (tapping VoiceMemos Record or opening Control Center / Cellular) ALWAYS land in the
 *      untruncated tail of the darwin_nvram blackbox ring buffer.
 *   3. Optional per-process warmup period (skip non-error startup chatter on audiomxd/mediaserverd
 *      during the first 18s after process launch).
 *   4. Periodic pulse (30s/50s/70s) for CommCenter/systemstatusd/SpringBoard plus a read-only
 *      SpringBoard STUIStatusBar / SBTelephonyManager snapshot to show exact cellularEntry vs
 *      secondaryCellularEntry fields with zero mutations.
 *   5. Redacts >=8-digit decimal runs (IMEI/IMSI/ICCID/phone numbers) and MAC addresses while
 *      preserving 0x... hex error codes.
 *
 * Host testing: compile with -DBIXI_OSLOG_HOST_TEST under ASan+UBSan to test redaction,
 * noise denylist, sliding window, warmup, and profile matching on Linux/macOS.
 */

#include <ctype.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef BIXI_OSLOG_HOST_TEST
#include <dispatch/dispatch.h>
#include <mach-o/dyld.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <os/log.h>
#include <pthread.h>
#include <sys/sysctl.h>
#include <time.h>
#include <unistd.h>

typedef struct os_log_message_s *os_log_message_t;
typedef void (^os_log_hook_t)(os_log_type_t type, os_log_message_t message);
extern os_log_hook_t os_log_set_hook(os_log_type_t level, os_log_hook_t hook);
extern char *os_log_copy_message_string(os_log_message_t message);
extern char *os_log_copy_decorated_message(os_log_type_t type, os_log_message_t message);
extern const void *_dyld_get_shared_cache_range(size_t *length);

#define BIXI_CACHE_BASE         0x180000000UL
#define BIXI_TRACE_PRIVACY_BYTE 0x1ecca1ce0UL /* libsystem_trace tools-privacy byte on 23G90 */
#endif

struct bixi_diag_profile {
	const char *proc;
	unsigned window_sec;
	unsigned window_limit;
	unsigned warmup_sec; /* skip non-error default/info logs before this many seconds */
	const char *keywords; /* '|'-delimited case-sensitive substrings */
};

struct bixi_rate_window {
	uint64_t win_start_sec;
	unsigned win_count;
	unsigned total_emitted;
	unsigned win_dropped;
};

/* Known harmless iOS 26 startup/chatter lines that previously filled quotas before repro. */
static const char bixi_noise_denylist[] =
	"com.apple.iokit.cfplugin|"
	"com.apple.iohid|"
	"HALS_UCPlugIn|"
	"com.apple.CFBundle:loading|"
	"rtaid::Detector|"
	"NodeFormatConverter|"
	"FigRoutingManagerContextUtilities|"
	"FigVolumeController|"
	"AirPlayRoutePrediction|"
	"SPEndpointManagerFactory|"
	"com.apple.FrontBoard:Common|"
	"com.apple.BoardServices:|"
	"com.apple.defaults:User Defaults|"
	"com.apple.app_launch_measurement|"
	"com.apple.UIKit:BackgroundTask|"
	"com.apple.calls.telephonyutilities|"
	"com.apple.xpc:connection|"
	"AVOutputDeviceDiscoverySession|"
	"AVInputDeviceDiscoverySession|"
	"cannot migrate AudioUnit assets|"
	"TellKernelAudioIOIsRunning";

static const struct bixi_diag_profile bixi_profiles[] = {
	{
		"audiomxd",
		5u,
		45u,
		18u,
		"VirtualAudio|Routing|Route|could not|input|Input|Codec|VoiceMemo|Spatial|Stereo|"
		"AudioMix|Exception|EXCEPTION|Error|error|fail|Fail|PlayAndRecord|Record|record|"
		"VMAudio|StartIO|StopIO|44100|48000|16000|24000|sampleRate|SampleRate|dspd|MCCs|"
		"ssrc|cpar|crrc|imdf|unsupported|Unsupported|Null_Device|Session|mic|Mic|reject|deny",
	},
	{
		"VoiceMemos",
		5u,
		50u,
		0u,
		"Error|error|fail|Fail|stop|Stop|audio|Audio|session|Session|engine|Engine|"
		"route|Route|format|Format|Spatial|Stereo|AudioMix|record|Record|VMAudio|"
		"input|Input|mic|Mic|TCC|perm|deny|denied|cancel|abort|start|Start|AVAudio|"
		"RC|capture|Capture|recorder|Recorder|unsupported|invalid",
	},
	{
		"mediaserverd",
		5u,
		35u,
		18u,
		"VoiceMemo|Record|record|PlayAndRecord|could not|Routing|Route|Codec|mic|Mic|"
		"input|Input|Spatial|Stereo|AudioMix|Error|error|fail|Fail|unsupported|deny|reject",
	},
	{
		"corespeechd",
		5u,
		25u,
		18u,
		"VoiceMemo|record|Record|audio|Audio|mic|Mic|input|Input|route|Route|Codec|"
		"Error|error|fail|Fail|stop|Stop|interrupt|Interrupt|preempt|Preempt|session|Session",
	},
	{
		"CommCenter",
		5u,
		45u,
		0u,
		"dual|Dual|slot|Slot|sub |Sub|secondary|Secondary|Second|signal|Signal|bar|Bar|"
		"inUse|InUse|active|Active|CUniq|roam|Roam|sim2|SIM2|label|Label|SystemStatus|"
		"STTelephony|publish|Serving|RegState|IMS|VoLTE|provision|Provision|Activation|"
		"activation|Mav20|context|Context|dataPreferred|voicePreferred|carrier|Carrier|"
		"display|Display|No Service|not ready|postpone|Postpone|subscription|Subscription",
	},
	{
		"systemstatusd",
		5u,
		40u,
		0u,
		"cellular|Cellular|secondary|Secondary|SIM|sim|status|Status|signal|Signal|"
		"bar|Bar|carrier|Carrier|service|Service|telephony|Telephony|slot|Slot|sub|Sub|"
		"publish|Publish|entry|Entry|data|Data|dual|Dual",
	},
	{
		"SpringBoard",
		5u,
		35u,
		0u,
		"STTelephony|secondaryCellular|cellularEntry|dualSIM|DualSIM|SBTelephony|"
		"SignalStrength|dataNetworkType|serviceState|StatusBar|carrier|Carrier|SIM",
	},
};

static const struct bixi_diag_profile *
bixi_select_profile(const char *proc)
{
	if (proc == NULL || *proc == '\0') {
		return NULL;
	}
	for (size_t i = 0; i < sizeof(bixi_profiles) / sizeof(bixi_profiles[0]); i++) {
		if (strcmp(proc, bixi_profiles[i].proc) == 0) {
			return &bixi_profiles[i];
		}
	}
	return NULL;
}

static bool
bixi_match_words(const char *text, const char *words)
{
	if (text == NULL || words == NULL || *words == '\0') {
		return false;
	}
	for (const char *w = words; *w != '\0';) {
		size_t len = strcspn(w, "|");
		if (len > 0) {
			for (const char *at = text; (at = strchr(at, w[0])) != NULL; at++) {
				if (strncmp(at, w, len) == 0) {
					return true;
				}
			}
		}
		w += len + (w[len] == '|' ? 1u : 0u);
	}
	return false;
}

static bool
bixi_is_noise(const char *text)
{
	return bixi_match_words(text, bixi_noise_denylist);
}

static bool
bixi_should_emit_text(const struct bixi_diag_profile *prof, bool is_err, uint64_t elapsed_sec, const char *text)
{
	if (prof == NULL || text == NULL || *text == '\0') {
		return false;
	}
	if (bixi_is_noise(text)) {
		return false;
	}
	if (is_err) {
		return true;
	}
	if (elapsed_sec < (uint64_t)prof->warmup_sec) {
		return false;
	}
	return bixi_match_words(text, prof->keywords);
}

static bool
bixi_window_allow(struct bixi_rate_window *w, uint64_t now_sec, unsigned window_sec, unsigned window_limit)
{
	if (w == NULL || window_limit == 0u) {
		return false;
	}
	if (window_sec == 0u) {
		window_sec = 1u;
	}
	if (w->win_start_sec == 0u || now_sec < w->win_start_sec || (now_sec - w->win_start_sec) >= (uint64_t)window_sec) {
		w->win_start_sec = now_sec;
		w->win_count = 0u;
		w->win_dropped = 0u;
	}
	if (w->win_count >= window_limit) {
		w->win_dropped++;
		return false;
	}
	w->win_count++;
	w->total_emitted++;
	return true;
}

static bool
bixi_is_mac_at(const char *s)
{
	if (s[0] == '\0' || s[1] == '\0' || s[2] == '\0') {
		return false;
	}
	char sep = s[2];
	if (sep != ':' && sep != '-') {
		return false;
	}
	for (int i = 0; i < 17; i++) {
		if (s[i] == '\0') {
			return false;
		}
		if (i % 3 == 2) {
			if (s[i] != sep) {
				return false;
			}
		} else if (!isxdigit((unsigned char)s[i])) {
			return false;
		}
	}
	if (isxdigit((unsigned char)s[17])) {
		return false;
	}
	return true;
}

/*
 * Copy `src` into `dst` (size `cap`), flattening CR/LF to spaces and redacting:
 *   - 6-octet MAC addresses (XX:XX:XX:XX:XX:XX or XX-XX-XX-XX-XX-XX) -> "<mac>"
 *   - >=8-digit decimal runs not part of a 0x hex token -> "<num>"
 * Always NUL-terminates `dst` when cap > 0. Returns output length.
 */
static size_t
bixi_redact_line(const char *src, char *dst, size_t cap)
{
	if (dst == NULL || cap == 0) {
		return 0;
	}
	if (src == NULL) {
		dst[0] = '\0';
		return 0;
	}
	size_t out = 0;
	const char *p = src;
	while (*p != '\0' && out + 1 < cap) {
		if (*p == '\n' || *p == '\r' || *p == '\t') {
			dst[out++] = ' ';
			p++;
			continue;
		}
		/* Preserve 0x... hex literals intact (error codes, pointers). */
		if (p[0] == '0' && (p[1] == 'x' || p[1] == 'X') && isxdigit((unsigned char)p[2])) {
			dst[out++] = *p++;
			if (out + 1 < cap) {
				dst[out++] = *p++;
			}
			while (isxdigit((unsigned char)*p) && out + 1 < cap) {
				dst[out++] = *p++;
			}
			continue;
		}
		/* Redact MAC addresses when starting on a non-hex boundary. */
		if ((p == src || !isxdigit((unsigned char)p[-1])) && bixi_is_mac_at(p)) {
			static const char rep[] = "<mac>";
			for (size_t k = 0; k < sizeof(rep) - 1u && out + 1 < cap; k++) {
				dst[out++] = rep[k];
			}
			p += 17;
			continue;
		}
		/* Redact >=8 consecutive decimal digits (IMEI, IMSI, ICCID, phone numbers). */
		if (isdigit((unsigned char)*p) && (p == src || !isxdigit((unsigned char)p[-1]))) {
			const char *q = p;
			while (isdigit((unsigned char)*q)) {
				q++;
			}
			size_t run = (size_t)(q - p);
			/* Only treat as pure decimal identifier if not followed by hex letter a-f/A-F. */
			bool trailing_hex = (*q >= 'a' && *q <= 'f') || (*q >= 'A' && *q <= 'F');
			if (run >= 8u && !trailing_hex) {
				static const char rep[] = "<num>";
				for (size_t k = 0; k < sizeof(rep) - 1u && out + 1 < cap; k++) {
					dst[out++] = rep[k];
				}
				p = q;
				continue;
			}
			while (p < q && out + 1 < cap) {
				dst[out++] = *p++;
			}
			continue;
		}
		dst[out++] = *p++;
	}
	dst[out] = '\0';
	return out;
}

#ifndef BIXI_OSLOG_HOST_TEST

static const struct bixi_diag_profile *active_profile;
static pthread_mutex_t rate_lock = PTHREAD_MUTEX_INITIALIZER;
static struct bixi_rate_window rate_win;
static atomic_uint seen_count;
static uint64_t start_mono_sec;
static os_log_hook_t prev_hook;
static _Thread_local int in_hook;

static uint64_t
bixi_mono_sec(void)
{
	struct timespec ts;
	if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
		return 1u;
	}
	return (uint64_t)ts.tv_sec + 1u;
}

static void
bixi_say(const char *text)
{
	(void)sysctlbyname("kern.annibale.say", NULL, NULL, (void *)text, strlen(text) + 1u);
}

static void
bixi_say_redacted(const char *tag, const char *raw)
{
	char clean[480];
	size_t clen = bixi_redact_line(raw, clean, sizeof(clean));
	char line[256];
	snprintf(line, sizeof(line), "bixi-diag[%s] %s: %s",
	    active_profile ? active_profile->proc : "?", tag, clean);
	bixi_say(line);
	if (clen > 195u) {
		char tail[256];
		snprintf(tail, sizeof(tail), "bixi-diag[%s]+: %s",
		    active_profile ? active_profile->proc : "?", clean + (clen - 195u));
		bixi_say(tail);
	}
}

static const char *
bixi_type_tag(os_log_type_t type)
{
	switch (type) {
	case OS_LOG_TYPE_ERROR:   return "E";
	case OS_LOG_TYPE_FAULT:   return "F";
	case OS_LOG_TYPE_INFO:    return "I";
	case OS_LOG_TYPE_DEBUG:   return "D";
	default:                  return "N";
	}
}

static void
bixi_unlock_private_log(void)
{
	size_t len = 0;
	const void *cache = _dyld_get_shared_cache_range(&len);
	if (cache == NULL || (uintptr_t)cache < BIXI_CACHE_BASE) {
		return;
	}
	uintptr_t offset = BIXI_TRACE_PRIVACY_BYTE - BIXI_CACHE_BASE;
	if (offset >= len) {
		return;
	}
	volatile uint8_t *byte = (volatile uint8_t *)((uintptr_t)cache + offset);
	if (*byte == 0u) {
		*byte = 1u;
	}
}

static char *
bixi_with_subsystem(os_log_type_t type, os_log_message_t message, char *text)
{
	char *decorated = os_log_copy_decorated_message(type, message);
	char *result = text;
	if (decorated == NULL) {
		return text;
	}
	size_t n = strlen(decorated);
	size_t t = strlen(text);
	if (n >= t + 2u && decorated[n - 1u] == '\n' && strncmp(decorated + n - t - 1u, text, t) == 0) {
		decorated[n - t - 2u] = '\0';
		char *at = strstr(decorated, "][");
		if (at != NULL && asprintf(&result, "%s %s", at + 1, text) < 0) {
			result = text;
		}
	}
	free(decorated);
	if (result != text) {
		free(text);
	}
	return result;
}

static void
bixi_forward_message(os_log_type_t type, os_log_message_t message)
{
	const struct bixi_diag_profile *prof = active_profile;
	if (prof == NULL || in_hook) {
		return;
	}
	in_hook = 1;
	(void)atomic_fetch_add_explicit(&seen_count, 1u, memory_order_relaxed);
	char *raw = os_log_copy_message_string(message);
	if (raw == NULL) {
		in_hook = 0;
		return;
	}
	raw = bixi_with_subsystem(type, message, raw);
	bool is_err = (type == OS_LOG_TYPE_ERROR || type == OS_LOG_TYPE_FAULT);
	uint64_t now_sec = bixi_mono_sec();
	uint64_t elapsed = now_sec >= start_mono_sec ? (now_sec - start_mono_sec) : 0u;
	if (!bixi_should_emit_text(prof, is_err, elapsed, raw)) {
		free(raw);
		in_hook = 0;
		return;
	}

	pthread_mutex_lock(&rate_lock);
	bool ok = bixi_window_allow(&rate_win, now_sec, prof->window_sec, prof->window_limit);
	pthread_mutex_unlock(&rate_lock);
	if (!ok) {
		free(raw);
		in_hook = 0;
		return;
	}

	bixi_say_redacted(bixi_type_tag(type), raw);
	free(raw);
	in_hook = 0;
}

/* --- Read-only SpringBoard Dual-SIM status-bar observer (zero mutations) --- */

typedef id (*bixi_msg_id0_t)(id, SEL);
typedef BOOL (*bixi_msg_bool0_t)(id, SEL);
typedef BOOL (*bixi_msg_bool_sel_t)(id, SEL, SEL);
typedef const char *(*bixi_msg_cstr0_t)(id, SEL);
typedef long (*bixi_msg_long0_t)(id, SEL);
typedef void (*bixi_sb_update_imp_t)(id, SEL, id);

static pthread_mutex_t sb_lock = PTHREAD_MUTEX_INITIALIZER;
static bixi_sb_update_imp_t orig_stui_update;
static uint64_t last_sb_snap_sec;
static char last_sb_pri[384];
static char last_sb_sec[384];

#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wcast-function-type"

static bool
bixi_objc_responds(id obj, SEL sel)
{
	if (obj == NULL || sel == NULL) {
		return false;
	}
	return ((bixi_msg_bool_sel_t)objc_msgSend)(obj, sel_registerName("respondsToSelector:"), sel) != NO;
}

static const char *
bixi_objc_desc(id obj)
{
	if (obj == NULL) {
		return "<nil>";
	}
	SEL dsel = sel_registerName("description");
	if (!bixi_objc_responds(obj, dsel)) {
		return "<no-desc>";
	}
	id str = ((bixi_msg_id0_t)objc_msgSend)(obj, dsel);
	if (str == NULL) {
		return "<nil-desc>";
	}
	SEL usel = sel_registerName("UTF8String");
	if (!bixi_objc_responds(str, usel)) {
		return "<non-str>";
	}
	const char *cstr = ((bixi_msg_cstr0_t)objc_msgSend)(str, usel);
	return cstr != NULL ? cstr : "<null>";
}

static void
bixi_record_sb_data(id data, bool force_emit)
{
	if (data == NULL) {
		return;
	}
	SEL s_pri = sel_registerName("cellularEntry");
	SEL s_sec = sel_registerName("secondaryCellularEntry");
	if (!bixi_objc_responds(data, s_pri) && !bixi_objc_responds(data, s_sec)) {
		return;
	}
	id pri = bixi_objc_responds(data, s_pri) ? ((bixi_msg_id0_t)objc_msgSend)(data, s_pri) : NULL;
	id sec = bixi_objc_responds(data, s_sec) ? ((bixi_msg_id0_t)objc_msgSend)(data, s_sec) : NULL;

	char pri_buf[384], sec_buf[384];
	bixi_redact_line(bixi_objc_desc(pri), pri_buf, sizeof(pri_buf));
	bixi_redact_line(bixi_objc_desc(sec), sec_buf, sizeof(sec_buf));

	uint64_t now = bixi_mono_sec();
	pthread_mutex_lock(&sb_lock);
	bool changed = (strcmp(pri_buf, last_sb_pri) != 0 || strcmp(sec_buf, last_sb_sec) != 0);
	bool emit = force_emit || changed || (now >= last_sb_snap_sec && (now - last_sb_snap_sec) >= 15u);
	if (emit) {
		strlcpy(last_sb_pri, pri_buf, sizeof(last_sb_pri));
		strlcpy(last_sb_sec, sec_buf, sizeof(last_sb_sec));
		last_sb_snap_sec = now;
	}
	pthread_mutex_unlock(&sb_lock);
	if (!emit) {
		return;
	}

	char line[480];
	snprintf(line, sizeof(line), "SB-Data pri=%s", pri_buf);
	bixi_say_redacted("SB", line);
	snprintf(line, sizeof(line), "SB-Data sec=%s", sec_buf);
	bixi_say_redacted("SB", line);
}

static void
bixi_stui_update_hook(id self, SEL selector, id data)
{
	if (orig_stui_update != NULL) {
		orig_stui_update(self, selector, data);
	}
	if (!in_hook) {
		in_hook = 1;
		bixi_record_sb_data(data, false);
		in_hook = 0;
	}
}

static void
bixi_try_hook_stui(const struct mach_header *header, intptr_t slide)
{
	(void)header;
	(void)slide;
	if (orig_stui_update != NULL) {
		return;
	}
	Class cls = objc_getClass("STUIStatusBar");
	if (cls == Nil) {
		return;
	}
	SEL sel = sel_registerName("updateWithData:");
	Method m = class_getInstanceMethod(cls, sel);
	const char *enc = m != NULL ? method_getTypeEncoding(m) : NULL;
	if (m == NULL || enc == NULL || strcmp(enc, "v24@0:8@16") != 0) {
		return;
	}
	orig_stui_update = (bixi_sb_update_imp_t)method_setImplementation(m, (IMP)bixi_stui_update_hook);
	bixi_say("bixi-diag[SpringBoard]: hooked STUIStatusBar updateWithData: (read-only)");
}

static void
bixi_sb_telephony_snapshot(unsigned sec)
{
	Class cls = objc_getClass("SBTelephonyManager");
	if (cls == Nil) {
		char msg[128];
		snprintf(msg, sizeof(msg), "bixi-diag[SpringBoard]: snap t=%us SBTelephonyManager=Nil", sec);
		bixi_say(msg);
		return;
	}
	SEL s_shared = sel_registerName("sharedTelephonyManagerIfExists");
	if (!bixi_objc_responds((id)cls, s_shared)) {
		s_shared = sel_registerName("sharedTelephonyManager");
	}
	if (!bixi_objc_responds((id)cls, s_shared)) {
		return;
	}
	id mgr = ((bixi_msg_id0_t)objc_msgSend)((id)cls, s_shared);
	if (mgr == NULL) {
		char msg[128];
		snprintf(msg, sizeof(msg), "bixi-diag[SpringBoard]: snap t=%us SBTelephonyManager=nil", sec);
		bixi_say(msg);
		return;
	}
	long has_cell = -1, dual_sim = -1, active_cnt = -1;
	SEL s_cell = sel_registerName("hasCellularTelephony");
	SEL s_dual = sel_registerName("isDualSIM");
	SEL s_cnt = sel_registerName("activeSubscriptionCount");
	if (bixi_objc_responds(mgr, s_cell)) {
		has_cell = ((bixi_msg_bool0_t)objc_msgSend)(mgr, s_cell) ? 1 : 0;
	}
	if (bixi_objc_responds(mgr, s_dual)) {
		dual_sim = ((bixi_msg_bool0_t)objc_msgSend)(mgr, s_dual) ? 1 : 0;
	}
	if (bixi_objc_responds(mgr, s_cnt)) {
		active_cnt = ((bixi_msg_long0_t)objc_msgSend)(mgr, s_cnt);
	}
	char pri_copy[384], sec_copy[384];
	pthread_mutex_lock(&sb_lock);
	strlcpy(pri_copy, last_sb_pri, sizeof(pri_copy));
	strlcpy(sec_copy, last_sb_sec, sizeof(sec_copy));
	pthread_mutex_unlock(&sb_lock);

	char msg[240];
	snprintf(msg, sizeof(msg),
	    "bixi-diag[SpringBoard]: snap t=%us hasCell=%ld dualSIM=%ld activeSubs=%ld lastSecLen=%zu",
	    sec, has_cell, dual_sim, active_cnt, strlen(sec_copy));
	bixi_say(msg);

	static const char *const info_sels[] = {
		"subscriptionInfo",
		"secondarySubscriptionInfo",
		"telephonyStateProvider",
	};
	for (size_t i = 0; i < sizeof(info_sels) / sizeof(info_sels[0]); i++) {
		SEL s = sel_registerName(info_sels[i]);
		if (bixi_objc_responds(mgr, s)) {
			id obj = ((bixi_msg_id0_t)objc_msgSend)(mgr, s);
			char line[480];
			snprintf(line, sizeof(line), "SB-TM.%s=%s", info_sels[i], bixi_objc_desc(obj));
			bixi_say_redacted("SB", line);
		}
	}
	if (pri_copy[0] != '\0') {
		char line[480];
		snprintf(line, sizeof(line), "SB-Last pri=%s", pri_copy);
		bixi_say_redacted("SB", line);
	}
	if (sec_copy[0] != '\0') {
		char line[480];
		snprintf(line, sizeof(line), "SB-Last sec=%s", sec_copy);
		bixi_say_redacted("SB", line);
	}
}

#pragma clang diagnostic pop

static void
bixi_schedule_pulses(const struct bixi_diag_profile *prof)
{
	bool want_pulse =
	    strcmp(prof->proc, "CommCenter") == 0 ||
	    strcmp(prof->proc, "systemstatusd") == 0 ||
	    strcmp(prof->proc, "SpringBoard") == 0 ||
	    strcmp(prof->proc, "audiomxd") == 0;
	if (!want_pulse) {
		return;
	}
	bool is_sb = strcmp(prof->proc, "SpringBoard") == 0;
	static const unsigned delays[] = { 30u, 50u, 70u };
	for (size_t i = 0; i < sizeof(delays) / sizeof(delays[0]); i++) {
		unsigned d = delays[i];
		dispatch_queue_t q = is_sb ? dispatch_get_main_queue()
		                           : dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_DEFAULT, 0);
		dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)d * NSEC_PER_SEC), q, ^{
			unsigned seen = atomic_load_explicit(&seen_count, memory_order_relaxed);
			pthread_mutex_lock(&rate_lock);
			unsigned emitted = rate_win.total_emitted;
			unsigned dropped = rate_win.win_dropped;
			pthread_mutex_unlock(&rate_lock);
			char msg[192];
			snprintf(msg, sizeof(msg), "bixi-diag[%s]: pulse t=%us pid=%d seen=%u emitted=%u drop=%u",
			    prof->proc, d, (int)getpid(), seen, emitted, dropped);
			bixi_say(msg);
			if (is_sb) {
				bixi_sb_telephony_snapshot(d);
			}
		});
	}
}

__attribute__((constructor)) static void
bixi_oslog_diag_init(void)
{
	const char *proc = getprogname();
	active_profile = bixi_select_profile(proc);
	if (active_profile == NULL) {
		return;
	}
	start_mono_sec = bixi_mono_sec();
	bixi_unlock_private_log();
	prev_hook = os_log_set_hook(OS_LOG_TYPE_DEFAULT, ^(os_log_type_t type, os_log_message_t message) {
		if (prev_hook != NULL) {
			prev_hook(type, message);
		}
		bixi_forward_message(type, message);
	});
	if (strcmp(active_profile->proc, "SpringBoard") == 0) {
		_dyld_register_func_for_add_image(bixi_try_hook_stui);
	}
	bixi_schedule_pulses(active_profile);
	char hello[160];
	snprintf(hello, sizeof(hello), "bixi-diag[%s]: armed v2 (win=%u/%us warmup=%us pid=%d)",
	    active_profile->proc, active_profile->window_limit, active_profile->window_sec,
	    active_profile->warmup_sec, (int)getpid());
	bixi_say(hello);
}

#endif /* !BIXI_OSLOG_HOST_TEST */
