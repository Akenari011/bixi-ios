/*
 * bixi_oslog_diag.c — Process-scoped, privacy-redacted os_log forwarder for bixi (SM8750 / iOS 26.6.2 23G90).
 *
 * Built as /annibale/lib/libbixi-oslog.dylib and injected via /annibale/etc/inject.conf into:
 *   audiomxd, VoiceMemos, CommCenter, systemstatusd, SpringBoard
 *
 * Goals:
 *   1. Capture exact Apple userland error lines for VoiceMemos recording stop (upstream #117)
 *      and Dual-SIM secondary status-bar omission (CommCenter -> systemstatusd -> SpringBoard).
 *   2. Strictly bound per-process line counts so kernel blackbox ring buffers never overflow.
 *   3. Redact any >=8-digit decimal runs (IMEI/IMSI/ICCID/phone numbers) and MAC addresses
 *      before emitting to kern.annibale.say.
 *
 * Host testing: compile with -DBIXI_OSLOG_HOST_TEST under ASan+UBSan to test redaction,
 * keyword matching, and profile selection on Linux/macOS.
 */

#include <ctype.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef BIXI_OSLOG_HOST_TEST
#include <os/log.h>
#include <sys/sysctl.h>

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
	unsigned limit;
	const char *keywords; /* '|'-delimited case-sensitive substrings */
};

static const struct bixi_diag_profile bixi_profiles[] = {
	{
		"audiomxd",
		220u,
		"Routing|could not|input|Codec|VoiceMemo|Spatial|Stereo|Exception|EXCEPTION|"
		"Error|error|failed|Failed|PlayAndRecord|Record|VMAudio|StartIO|StopIO|"
		"44100|48000|16000|dspd|MCCs|ssrc|RouteConfiguration|"
		"cpar|crrc|imdf|unsupported|Unsupported|Null_Device|Active|Inactive",
	},
	{
		"VoiceMemos",
		150u,
		"Error|error|fail|Fail|stop|Stop|audio|Audio|session|Session|engine|Engine|"
		"route|Route|format|Format|Spatial|Stereo|record|Record|VMAudio|input|Input|"
		"mic|Mic|TCC|perm|deny|denied|cancel|abort",
	},
	{
		"CommCenter",
		280u,
		"dual|Dual|slot|Slot|sub |Sub|secondary|Secondary|Second|signal|Signal|bar|Bar|"
		"inUse|InUse|active|Active|CUniq|roam|Roam|sim2|SIM2|label|Label|SystemStatus|"
		"STTelephony|publish|Serving|RegState|IMS|VoLTE|provision|Provision|Activation|"
		"activation|Mav20|context|Context|dataPreferred|voicePreferred|carrier|Carrier|"
		"display|Display|No Service|not ready|postpone|Postpone|subscription|Subscription",
	},
	{
		"systemstatusd",
		180u,
		"cellular|Cellular|secondary|Secondary|SIM|sim|status|Status|signal|Signal|"
		"bar|Bar|carrier|Carrier|service|Service|telephony|Telephony|slot|Slot|sub|Sub|"
		"publish|Publish|entry|Entry|data|Data",
	},
	{
		"SpringBoard",
		120u,
		"STTelephony|secondaryCellular|cellularEntry|dualSIM|DualSIM|SBTelephony|"
		"SignalStrength|dataNetworkType|serviceState|StatusBar|carrier|Carrier",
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
static atomic_uint emitted_count;
static os_log_hook_t prev_hook;
static _Thread_local int in_hook;

static void
bixi_say(const char *text)
{
	(void)sysctlbyname("kern.annibale.say", NULL, NULL, (void *)text, strlen(text) + 1u);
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
	char *raw = os_log_copy_message_string(message);
	if (raw == NULL) {
		in_hook = 0;
		return;
	}
	raw = bixi_with_subsystem(type, message, raw);
	bool is_err = (type == OS_LOG_TYPE_ERROR || type == OS_LOG_TYPE_FAULT);
	if (!is_err && !bixi_match_words(raw, prof->keywords)) {
		free(raw);
		in_hook = 0;
		return;
	}
	unsigned idx = atomic_fetch_add_explicit(&emitted_count, 1u, memory_order_relaxed);
	if (idx >= prof->limit) {
		if (idx == prof->limit) {
			char lim[128];
			snprintf(lim, sizeof(lim), "bixi-diag[%s]: line cap %u reached", prof->proc, prof->limit);
			bixi_say(lim);
		}
		free(raw);
		in_hook = 0;
		return;
	}

	char clean[512];
	size_t clen = bixi_redact_line(raw, clean, sizeof(clean));
	free(raw);

	char line[256];
	snprintf(line, sizeof(line), "bixi-diag[%s] %s: %s", prof->proc, bixi_type_tag(type), clean);
	bixi_say(line);
	if (clen > 200u) {
		char tail[256];
		const char *tptr = clen > 200u ? clean + (clen - 200u) : clean;
		snprintf(tail, sizeof(tail), "bixi-diag[%s]+: %s", prof->proc, tptr);
		bixi_say(tail);
	}
	in_hook = 0;
}

__attribute__((constructor)) static void
bixi_oslog_diag_init(void)
{
	const char *proc = getprogname();
	active_profile = bixi_select_profile(proc);
	if (active_profile == NULL) {
		return;
	}
	bixi_unlock_private_log();
	prev_hook = os_log_set_hook(OS_LOG_TYPE_DEFAULT, ^(os_log_type_t type, os_log_message_t message) {
		if (prev_hook != NULL) {
			prev_hook(type, message);
		}
		bixi_forward_message(type, message);
	});
	char hello[128];
	snprintf(hello, sizeof(hello), "bixi-diag[%s]: armed (cap=%u)", active_profile->proc, active_profile->limit);
	bixi_say(hello);
}

#endif /* !BIXI_OSLOG_HOST_TEST */
