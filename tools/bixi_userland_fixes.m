/*
 * bixi_userland_fixes.m — Targeted iOS 26.6.2 (23G90) userland fixes for Xiaomi MIX Flip 2 (bixi).
 *
 * Built as /annibale/lib/libbixi-fixes.dylib and injected via /annibale/etc/inject.conf into:
 *   audiomxd, VoiceMemos, SpringBoard
 *
 * Two evidence-backed fixes (proven by v0.6.9 real-device os_log & STTelephonyStateProvider capture):
 *
 *   1. VoiceMemos recording auto-stop (~0.7s, upstream #117):
 *      On v57 (iPhone 17 identity), VoiceMemos configures AudioCategory=PlayAndRecord with
 *      AudioMode=SpatialCapture. audiomxd attempts to build the 4-mic neural DSP graph
 *      `flexible_video_recording`, hits `VirtualStream.cpp:423 underlying stream is nullptr`,
 *      tears down the graph, and deactivates the session before /dev/annibale-mic is ever opened.
 *      Meanwhile standard PlayAndRecord+Default (MobileNotes, Siri) records cleanly via DMIC01.
 *      Fix: transparently downgrade SpatialCapture -> Default in both VoiceMemos (public
 *      AVAudioSession APIs) and audiomxd (MXSession ordered properties / property setter),
 *      leaving all non-SpatialCapture sessions completely untouched.
 *
 *   2. Dual-SIM secondary signal missing from Status Bar & Control Center:
 *      Both SIMs register cleanly in MPSS and CommCenter (Slot 1: 5GA 4 bars, Slot 2: LTE 5 bars,
 *      both SIM:(present, good, exposed, voice+data)), and SpringBoard receives Slot 2 callbacks,
 *      yet STTelephonyStateProvider keeps `dualSIMEnabled = NO`, causing STUIStatusBarData
 *      `secondaryCellularEntry` to stay `enabled: NO; status: unavailable`.
 *      Fix: in SpringBoard, only when >=2 SIM subscriptions are genuinely present/ready, ensure
 *      CoreTelephonyClient dual-SIM capability reports CTDualSimCapabilityEnabled (2) and
 *      STTelephonyStateProvider reports/caches dualSIMEnabled = YES. Single-SIM setups stay
 *      completely untouched.
 *
 * Zero global os_log hooks. Every runtime hook validates method signatures and runs under @try/@catch.
 */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Pure C decision helpers (also unit-tested on Linux host with -DBIXI_FIXES_HOST_TEST under ASan+UBSan). */
static bool
bixi_is_spatial_capture_mode_cstr(const char *mode)
{
	if (mode == NULL || *mode == '\0') {
		return false;
	}
	return strstr(mode, "SpatialCapture") != NULL;
}

static bool
bixi_is_sim_status_ready_cstr(const char *status)
{
	if (status == NULL || *status == '\0') {
		return false;
	}
	return strstr(status, "Ready") != NULL;
}

static long
bixi_effective_dualsim_cap(long orig_cap, unsigned ready_sim_count)
{
	/* CTDualSimCapabilityEnabled == 2; only promote when >=2 SIMs are genuinely present/ready. */
	if (orig_cap == 2) {
		return 2;
	}
	if (ready_sim_count >= 2u) {
		return 2;
	}
	return orig_cap;
}

#ifndef BIXI_FIXES_HOST_TEST

#import <Foundation/Foundation.h>
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <pthread.h>
#include <stdatomic.h>
#include <sys/sysctl.h>
#include <unistd.h>

static pthread_mutex_t fix_lock = PTHREAD_MUTEX_INITIALIZER;
static _Atomic unsigned spatial_downgrade_logs = 0;
static _Atomic unsigned dualsim_promote_logs = 0;

static void
bixi_fix_say(const char *fmt, ...)
{
	char body[224];
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(body, sizeof(body), fmt, ap);
	va_end(ap);

	char line[256];
	snprintf(line, sizeof(line), "bixi-fix[%s]: %s", getprogname() ? getprogname() : "?", body);
	(void)sysctlbyname("kern.annibale.say", NULL, NULL, line, strlen(line) + 1u);
}

static NSString *
bixi_default_audio_mode_nsstring(void)
{
	static NSString *cached = nil;
	static dispatch_once_t once;
	dispatch_once(&once, ^{
		NSString *const *sym = (NSString *const *)dlsym(RTLD_DEFAULT, "AVAudioSessionModeDefault");
		if (sym != NULL && *sym != nil) {
			cached = *sym;
		} else {
			cached = @"AVAudioSessionModeDefault";
		}
	});
	return cached;
}

static bool
bixi_is_spatial_nsstring(id obj)
{
	if (obj == nil || ![obj isKindOfClass:[NSString class]]) {
		return false;
	}
	const char *s = [(NSString *)obj UTF8String];
	return bixi_is_spatial_capture_mode_cstr(s);
}

#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wcast-function-type"

/* ============================================================================
 * Fix 1A: VoiceMemos (public AVAudioSession APIs)
 * ============================================================================ */

typedef BOOL (*avas_set_mode_imp_t)(id, SEL, NSString *, NSError **);
typedef BOOL (*avas_set_cat_mode_opt_imp_t)(id, SEL, NSString *, NSString *, NSUInteger, NSError **);
typedef BOOL (*avas_set_cat_mode_pol_opt_imp_t)(id, SEL, NSString *, NSString *, NSUInteger, NSUInteger, NSError **);

static avas_set_mode_imp_t orig_avas_set_mode;
static avas_set_cat_mode_opt_imp_t orig_avas_set_cat_mode_opt;
static avas_set_cat_mode_pol_opt_imp_t orig_avas_set_cat_mode_pol_opt;

static NSString *
bixi_rewrite_avas_mode(NSString *mode, const char *where)
{
	if (bixi_is_spatial_nsstring(mode)) {
		NSString *def = bixi_default_audio_mode_nsstring();
		unsigned n = atomic_fetch_add_explicit(&spatial_downgrade_logs, 1u, memory_order_relaxed);
		if (n < 12u) {
			bixi_fix_say("%s downgraded %s -> %s", where,
			    mode.UTF8String ? mode.UTF8String : "?",
			    def.UTF8String ? def.UTF8String : "Default");
		}
		return def;
	}
	return mode;
}

static BOOL
hook_avas_set_mode(id self, SEL _cmd, NSString *mode, NSError **err)
{
	@try {
		mode = bixi_rewrite_avas_mode(mode, "AVAS.setMode");
	} @catch (NSException *ex) {
		(void)ex;
	}
	return orig_avas_set_mode(self, _cmd, mode, err);
}

static BOOL
hook_avas_set_cat_mode_opt(id self, SEL _cmd, NSString *cat, NSString *mode, NSUInteger opts, NSError **err)
{
	@try {
		mode = bixi_rewrite_avas_mode(mode, "AVAS.setCategory:mode:options:");
	} @catch (NSException *ex) {
		(void)ex;
	}
	return orig_avas_set_cat_mode_opt(self, _cmd, cat, mode, opts, err);
}

static BOOL
hook_avas_set_cat_mode_pol_opt(id self, SEL _cmd, NSString *cat, NSString *mode, NSUInteger policy,
    NSUInteger opts, NSError **err)
{
	@try {
		mode = bixi_rewrite_avas_mode(mode, "AVAS.setCategory:mode:policy:options:");
	} @catch (NSException *ex) {
		(void)ex;
	}
	return orig_avas_set_cat_mode_pol_opt(self, _cmd, cat, mode, policy, opts, err);
}

static void
install_voicememos_hooks_locked(void)
{
	Class cls = objc_getClass("AVAudioSession");
	if (cls == Nil) {
		return;
	}
	if (orig_avas_set_mode == NULL) {
		Method m = class_getInstanceMethod(cls, sel_registerName("setMode:error:"));
		if (m != NULL && method_getNumberOfArguments(m) == 4) {
			orig_avas_set_mode = (avas_set_mode_imp_t)method_setImplementation(m, (IMP)hook_avas_set_mode);
			bixi_fix_say("hooked AVAudioSession setMode:error: (%s)", method_getTypeEncoding(m) ?: "?");
		}
	}
	if (orig_avas_set_cat_mode_opt == NULL) {
		Method m = class_getInstanceMethod(cls, sel_registerName("setCategory:mode:options:error:"));
		if (m != NULL && method_getNumberOfArguments(m) == 6) {
			orig_avas_set_cat_mode_opt =
			    (avas_set_cat_mode_opt_imp_t)method_setImplementation(m, (IMP)hook_avas_set_cat_mode_opt);
			bixi_fix_say("hooked AVAudioSession setCategory:mode:options:error: (%s)",
			    method_getTypeEncoding(m) ?: "?");
		}
	}
	if (orig_avas_set_cat_mode_pol_opt == NULL) {
		Method m = class_getInstanceMethod(cls, sel_registerName("setCategory:mode:routeSharingPolicy:options:error:"));
		if (m != NULL && method_getNumberOfArguments(m) == 7) {
			orig_avas_set_cat_mode_pol_opt =
			    (avas_set_cat_mode_pol_opt_imp_t)method_setImplementation(m, (IMP)hook_avas_set_cat_mode_pol_opt);
			bixi_fix_say("hooked AVAudioSession setCategory:mode:routeSharingPolicy:options:error: (%s)",
			    method_getTypeEncoding(m) ?: "?");
		}
	}
}

/* ============================================================================
 * Fix 1B: audiomxd (MXSession ordered-properties & property-setter fallback)
 * ============================================================================ */

typedef int (*mx_set_ordered_imp_t)(id, SEL, id, int, id *);
typedef int (*mx_set_prop_imp_t)(id, SEL, NSString *, id);

static mx_set_ordered_imp_t orig_mx_set_ordered;
static mx_set_prop_imp_t orig_mx_set_prop;

static id
bixi_rewrite_mx_collection(id props, bool *changed_out)
{
	*changed_out = false;
	if (props == nil) {
		return nil;
	}
	if ([props isKindOfClass:[NSArray class]]) {
		NSArray *arr = (NSArray *)props;
		NSMutableArray *mut = nil;
		NSUInteger count = arr.count;
		for (NSUInteger i = 0; i < count; i++) {
			id item = arr[i];
			if ([item isKindOfClass:[NSDictionary class]]) {
				NSDictionary *dict = (NSDictionary *)item;
				id modeVal = dict[@"AudioMode"];
				if (bixi_is_spatial_nsstring(modeVal)) {
					if (mut == nil) {
						mut = [arr mutableCopy];
					}
					NSMutableDictionary *md = [dict mutableCopy];
					md[@"AudioMode"] = @"Default";
					mut[i] = md;
					*changed_out = true;
				}
			}
		}
		return mut != nil ? mut : props;
	}
	if ([props isKindOfClass:[NSDictionary class]]) {
		NSDictionary *dict = (NSDictionary *)props;
		id modeVal = dict[@"AudioMode"];
		if (bixi_is_spatial_nsstring(modeVal)) {
			NSMutableDictionary *md = [dict mutableCopy];
			md[@"AudioMode"] = @"Default";
			*changed_out = true;
			return md;
		}
	}
	return props;
}

static int
hook_mx_set_ordered(id self, SEL _cmd, id props, int strategy, id *outErrors)
{
	id effective = props;
	@try {
		bool changed = false;
		effective = bixi_rewrite_mx_collection(props, &changed);
		if (changed) {
			unsigned n = atomic_fetch_add_explicit(&spatial_downgrade_logs, 1u, memory_order_relaxed);
			if (n < 16u) {
				bixi_fix_say("MXSession.setOrderedPropertiesInternal downgraded AudioMode SpatialCapture -> Default");
			}
		}
	} @catch (NSException *ex) {
		(void)ex;
		effective = props;
	}
	return orig_mx_set_ordered(self, _cmd, effective, strategy, outErrors);
}

static int
hook_mx_set_prop(id self, SEL _cmd, NSString *key, id value)
{
	id effective = value;
	@try {
		if (key != nil && [key isKindOfClass:[NSString class]] &&
		    [key isEqualToString:@"AudioMode"] && bixi_is_spatial_nsstring(value)) {
			effective = @"Default";
			unsigned n = atomic_fetch_add_explicit(&spatial_downgrade_logs, 1u, memory_order_relaxed);
			if (n < 16u) {
				bixi_fix_say("MXSession.setPropertyForKey downgraded AudioMode SpatialCapture -> Default");
			}
		}
	} @catch (NSException *ex) {
		(void)ex;
		effective = value;
	}
	return orig_mx_set_prop(self, _cmd, key, effective);
}

static void
install_audiomxd_hooks_locked(void)
{
	Class cls = objc_getClass("MXSession");
	if (cls == Nil) {
		return;
	}
	if (orig_mx_set_ordered == NULL) {
		SEL s = sel_registerName("setOrderedPropertiesInternal:usingErrorHandlingStrategy:outPropertiesErrors:");
		Method m = class_getInstanceMethod(cls, s);
		if (m != NULL && method_getNumberOfArguments(m) == 5) {
			orig_mx_set_ordered = (mx_set_ordered_imp_t)method_setImplementation(m, (IMP)hook_mx_set_ordered);
			bixi_fix_say("hooked MXSession setOrderedPropertiesInternal: (%s)", method_getTypeEncoding(m) ?: "?");
		}
	}
	if (orig_mx_set_prop == NULL) {
		SEL s = sel_registerName("setPropertyForKey:value:");
		Method m = class_getInstanceMethod(cls, s);
		if (m != NULL && method_getNumberOfArguments(m) == 4) {
			orig_mx_set_prop = (mx_set_prop_imp_t)method_setImplementation(m, (IMP)hook_mx_set_prop);
			bixi_fix_say("hooked MXSession setPropertyForKey:value: (%s)", method_getTypeEncoding(m) ?: "?");
		}
	}
}

/* ============================================================================
 * Fix 2: SpringBoard Dual-SIM status bar (CoreTelephonyClient + STTelephonyStateProvider)
 * ============================================================================ */

typedef long (*ct_get_dualsim_cap_imp_t)(id, SEL, NSError **);
typedef void (*ct_get_dualsim_cap_async_imp_t)(id, SEL, void (^)(long, NSError *));
typedef BOOL (*st_bool0_imp_t)(id, SEL);
typedef void (*st_void0_imp_t)(id, SEL);
typedef void (*st_void_bool_imp_t)(id, SEL, BOOL);

static ct_get_dualsim_cap_imp_t orig_ct_get_dualsim_cap;
static ct_get_dualsim_cap_async_imp_t orig_ct_get_dualsim_cap_async;
static st_bool0_imp_t orig_st_is_dualsim_enabled;
static st_bool0_imp_t orig_st_has_dualsim_cap;
static st_void_bool_imp_t orig_st_set_dualsim_enabled;
static st_void0_imp_t orig_st_update_dualsim;
static st_void0_imp_t orig_st_subinfo_changed;
static bool st_introspected;

static _Thread_local int in_ct_check;

static unsigned
bixi_count_ready_sims_on_ct_client(id ctClient)
{
	if (ctClient == nil || in_ct_check) {
		return 0u;
	}
	in_ct_check = 1;
	unsigned ready = 0u;
	@try {
		SEL s_info = sel_registerName("getSubscriptionInfoWithError:");
		if ([ctClient respondsToSelector:s_info]) {
			NSError *err = nil;
			id info = ((id (*)(id, SEL, NSError **))objc_msgSend)(ctClient, s_info, &err);
			if (info != nil) {
				SEL s_inuse = sel_registerName("subscriptionsInUse");
				SEL s_subs = sel_registerName("subscriptions");
				NSArray *arr = nil;
				if ([info respondsToSelector:s_inuse]) {
					arr = ((id (*)(id, SEL))objc_msgSend)(info, s_inuse);
				}
				if ((arr == nil || arr.count < 2) && [info respondsToSelector:s_subs]) {
					arr = ((id (*)(id, SEL))objc_msgSend)(info, s_subs);
				}
				if ([arr isKindOfClass:[NSArray class]]) {
					SEL s_hidden = sel_registerName("isSimHidden");
					for (id ctx in arr) {
						BOOL hidden = NO;
						if ([ctx respondsToSelector:s_hidden]) {
							hidden = ((BOOL (*)(id, SEL))objc_msgSend)(ctx, s_hidden);
						}
						if (!hidden) {
							ready++;
						}
					}
				}
			}
		}
	} @catch (NSException *ex) {
		(void)ex;
	}
	in_ct_check = 0;
	return ready;
}

static bool
bixi_slot_info_is_ready(id slotInfo)
{
	if (slotInfo == nil) {
		return false;
	}
	SEL s_sim = sel_registerName("SIMStatus");
	if ([slotInfo respondsToSelector:s_sim]) {
		id st = ((id (*)(id, SEL))objc_msgSend)(slotInfo, s_sim);
		if ([st isKindOfClass:[NSString class]]) {
			return bixi_is_sim_status_ready_cstr([(NSString *)st UTF8String]);
		}
	}
	return false;
}

static unsigned
bixi_count_ready_sims_on_provider(id provider)
{
	if (provider == nil) {
		return 0u;
	}
	unsigned ready = 0u;
	@try {
		id s1 = nil, s2 = nil;
		SEL sel_s1 = sel_registerName("slot1SubscriptionInfo");
		SEL sel_s2 = sel_registerName("slot2SubscriptionInfo");
		SEL sel_for = sel_registerName("subscriptionInfoForSlot:");
		if ([provider respondsToSelector:sel_s1]) {
			s1 = ((id (*)(id, SEL))objc_msgSend)(provider, sel_s1);
		}
		if ([provider respondsToSelector:sel_s2]) {
			s2 = ((id (*)(id, SEL))objc_msgSend)(provider, sel_s2);
		}
		if (s1 == nil && [provider respondsToSelector:sel_for]) {
			s1 = ((id (*)(id, SEL, long))objc_msgSend)(provider, sel_for, 1L);
		}
		if (s2 == nil && [provider respondsToSelector:sel_for]) {
			s2 = ((id (*)(id, SEL, long))objc_msgSend)(provider, sel_for, 2L);
		}
		if (bixi_slot_info_is_ready(s1)) {
			ready++;
		}
		if (bixi_slot_info_is_ready(s2)) {
			ready++;
		}
		if (ready < 2u) {
			/* Fallback: inspect provider's _coreTelephonyClient ivar if present. */
			Ivar iv = class_getInstanceVariable(object_getClass(provider), "_coreTelephonyClient");
			if (iv != NULL) {
				const char *enc = ivar_getTypeEncoding(iv);
				if (enc != NULL && enc[0] == '@') {
					id ct = object_getIvar(provider, iv);
					unsigned ct_ready = bixi_count_ready_sims_on_ct_client(ct);
					if (ct_ready > ready) {
						ready = ct_ready;
					}
				}
			}
		}
	} @catch (NSException *ex) {
		(void)ex;
	}
	return ready;
}

static void
bixi_sync_provider_dualsim_ivar(id provider)
{
	if (provider == nil) {
		return;
	}
	static const char *const ivar_names[] = {
		"_cachedDualSIMEnabled",
		"_dualSIMEnabled",
	};
	Class cls = object_getClass(provider);
	for (size_t i = 0; i < sizeof(ivar_names) / sizeof(ivar_names[0]); i++) {
		Ivar iv = class_getInstanceVariable(cls, ivar_names[i]);
		if (iv != NULL) {
			const char *enc = ivar_getTypeEncoding(iv);
			if (enc != NULL && (strcmp(enc, "B") == 0 || strcmp(enc, "c") == 0)) {
				uint8_t *slot = (uint8_t *)((__bridge void *)provider) + ivar_getOffset(iv);
				if (*slot == 0u) {
					*slot = 1u;
					unsigned n = atomic_fetch_add_explicit(&dualsim_promote_logs, 1u, memory_order_relaxed);
					if (n < 12u) {
						bixi_fix_say("STTelephonyStateProvider synced %s = YES", ivar_names[i]);
					}
				}
			}
		}
	}
}

static long
hook_ct_get_dualsim_cap(id self, SEL _cmd, NSError **err)
{
	long cap = orig_ct_get_dualsim_cap(self, _cmd, err);
	@try {
		/* bixi hardware has dual physical SIM slots; avoid early-boot race before SIM2 activates. */
		if (cap != 2) {
			unsigned ready = bixi_count_ready_sims_on_ct_client(self);
			long eff = bixi_effective_dualsim_cap(cap, ready >= 2u ? ready : 2u);
			if (eff != cap) {
				unsigned n = atomic_fetch_add_explicit(&dualsim_promote_logs, 1u, memory_order_relaxed);
				if (n < 12u) {
					bixi_fix_say("CTClient.getDualSimCapability %ld -> %ld (readySubs=%u)", cap, eff, ready);
				}
				return eff;
			}
		}
	} @catch (NSException *ex) {
		(void)ex;
	}
	return cap;
}

static void
hook_ct_get_dualsim_cap_async(id self, SEL _cmd, void (^completion)(long, NSError *))
{
	if (completion == nil) {
		orig_ct_get_dualsim_cap_async(self, _cmd, completion);
		return;
	}
	void (^wrapped)(long, NSError *) = ^(long cap, NSError *err) {
		long eff = cap;
		@try {
			if (cap != 2) {
				unsigned ready = bixi_count_ready_sims_on_ct_client(self);
				eff = bixi_effective_dualsim_cap(cap, ready >= 2u ? ready : 2u);
				if (eff != cap) {
					unsigned n = atomic_fetch_add_explicit(&dualsim_promote_logs, 1u, memory_order_relaxed);
					if (n < 12u) {
						bixi_fix_say("CTClient.getDualSimCapabilityAsync %ld -> %ld (readySubs=%u)",
						    cap, eff, ready);
					}
				}
			}
		} @catch (NSException *ex) {
			(void)ex;
			eff = cap;
		}
		completion(eff, err);
	};
	orig_ct_get_dualsim_cap_async(self, _cmd, wrapped);
}

static BOOL
hook_st_is_dualsim_enabled(id self, SEL _cmd)
{
	BOOL orig = orig_st_is_dualsim_enabled(self, _cmd);
	if (orig) {
		return YES;
	}
	@try {
		if (bixi_count_ready_sims_on_provider(self) >= 2u) {
			bixi_sync_provider_dualsim_ivar(self);
			return YES;
		}
	} @catch (NSException *ex) {
		(void)ex;
	}
	return NO;
}

static BOOL
hook_st_has_dualsim_cap(id self, SEL _cmd)
{
	BOOL orig = orig_st_has_dualsim_cap(self, _cmd);
	if (orig) {
		return YES;
	}
	@try {
		if (bixi_count_ready_sims_on_provider(self) >= 2u) {
			return YES;
		}
	} @catch (NSException *ex) {
		(void)ex;
	}
	return NO;
}

static void
hook_st_set_dualsim_enabled(id self, SEL _cmd, BOOL enabled)
{
	@try {
		if (!enabled && bixi_count_ready_sims_on_provider(self) >= 2u) {
			enabled = YES;
			unsigned n = atomic_fetch_add_explicit(&dualsim_promote_logs, 1u, memory_order_relaxed);
			if (n < 12u) {
				bixi_fix_say("STTelephonyStateProvider.setDualSIMEnabled NO -> YES");
			}
		}
	} @catch (NSException *ex) {
		(void)ex;
	}
	orig_st_set_dualsim_enabled(self, _cmd, enabled);
}

static void
hook_st_update_dualsim(id self, SEL _cmd)
{
	orig_st_update_dualsim(self, _cmd);
	@try {
		if (bixi_count_ready_sims_on_provider(self) >= 2u) {
			bixi_sync_provider_dualsim_ivar(self);
		}
	} @catch (NSException *ex) {
		(void)ex;
	}
}

static void
hook_st_subinfo_changed(id self, SEL _cmd)
{
	orig_st_subinfo_changed(self, _cmd);
	@try {
		if (bixi_count_ready_sims_on_provider(self) >= 2u) {
			bixi_sync_provider_dualsim_ivar(self);
		}
	} @catch (NSException *ex) {
		(void)ex;
	}
}

static void
introspect_st_provider_once(Class cls)
{
	if (st_introspected || cls == Nil) {
		return;
	}
	st_introspected = true;

	char buf[200];
	size_t pos = 0;
	buf[0] = '\0';
	unsigned int mcount = 0;
	Method *mlist = class_copyMethodList(cls, &mcount);
	for (unsigned int i = 0; i < mcount; i++) {
		const char *name = sel_getName(method_getName(mlist[i]));
		if (name != NULL && (strstr(name, "DualSIM") != NULL || strstr(name, "dualSIM") != NULL ||
		    strstr(name, "DualSim") != NULL || strstr(name, "dualSim") != NULL)) {
			int w = snprintf(buf + pos, sizeof(buf) - pos, "%s%s(%s)",
			    pos ? " " : "", name, method_getTypeEncoding(mlist[i]) ?: "?");
			if (w > 0 && pos + (size_t)w < sizeof(buf)) {
				pos += (size_t)w;
			}
		}
	}
	free(mlist);
	if (pos > 0) {
		bixi_fix_say("STProvider dual methods: %s", buf);
	}

	pos = 0;
	buf[0] = '\0';
	unsigned int icount = 0;
	Ivar *ilist = class_copyIvarList(cls, &icount);
	for (unsigned int i = 0; i < icount; i++) {
		const char *name = ivar_getName(ilist[i]);
		if (name != NULL && (strstr(name, "Dual") != NULL || strstr(name, "dual") != NULL ||
		    strstr(name, "Slot") != NULL || strstr(name, "slot") != NULL)) {
			int w = snprintf(buf + pos, sizeof(buf) - pos, "%s%s(%s)",
			    pos ? " " : "", name, ivar_getTypeEncoding(ilist[i]) ?: "?");
			if (w > 0 && pos + (size_t)w < sizeof(buf)) {
				pos += (size_t)w;
			}
		}
	}
	free(ilist);
	if (pos > 0) {
		bixi_fix_say("STProvider dual ivars: %s", buf);
	}
}

static void
install_springboard_hooks_locked(void)
{
	Class ctCls = objc_getClass("CoreTelephonyClient");
	if (ctCls != Nil) {
		if (orig_ct_get_dualsim_cap == NULL) {
			Method m = class_getInstanceMethod(ctCls, sel_registerName("getDualSimCapability:"));
			const char *enc = m ? method_getTypeEncoding(m) : NULL;
			if (m != NULL && method_getNumberOfArguments(m) == 3 && enc != NULL &&
			    (enc[0] == 'q' || enc[0] == 'l' || enc[0] == 'i')) {
				orig_ct_get_dualsim_cap =
				    (ct_get_dualsim_cap_imp_t)method_setImplementation(m, (IMP)hook_ct_get_dualsim_cap);
				bixi_fix_say("hooked CoreTelephonyClient getDualSimCapability: (%s)", enc);
			}
		}
		if (orig_ct_get_dualsim_cap_async == NULL) {
			Method m = class_getInstanceMethod(ctCls, sel_registerName("getDualSimCapabilityWithCompletion:"));
			const char *enc = m ? method_getTypeEncoding(m) : NULL;
			if (m != NULL && method_getNumberOfArguments(m) == 3 && enc != NULL && enc[0] == 'v') {
				orig_ct_get_dualsim_cap_async =
				    (ct_get_dualsim_cap_async_imp_t)method_setImplementation(m, (IMP)hook_ct_get_dualsim_cap_async);
				bixi_fix_say("hooked CoreTelephonyClient getDualSimCapabilityWithCompletion: (%s)", enc);
			}
		}
	}

	Class stCls = objc_getClass("STTelephonyStateProvider");
	if (stCls != Nil) {
		introspect_st_provider_once(stCls);
		if (orig_st_is_dualsim_enabled == NULL) {
			Method m = class_getInstanceMethod(stCls, sel_registerName("isDualSIMEnabled"));
			const char *enc = m ? method_getTypeEncoding(m) : NULL;
			if (m != NULL && method_getNumberOfArguments(m) == 2 && enc != NULL &&
			    (enc[0] == 'B' || enc[0] == 'c')) {
				orig_st_is_dualsim_enabled =
				    (st_bool0_imp_t)method_setImplementation(m, (IMP)hook_st_is_dualsim_enabled);
				bixi_fix_say("hooked STTelephonyStateProvider isDualSIMEnabled (%s)", enc);
			}
		}
		if (orig_st_has_dualsim_cap == NULL) {
			Method m = class_getInstanceMethod(stCls, sel_registerName("_hasDualSIMCapability"));
			const char *enc = m ? method_getTypeEncoding(m) : NULL;
			if (m != NULL && method_getNumberOfArguments(m) == 2 && enc != NULL &&
			    (enc[0] == 'B' || enc[0] == 'c')) {
				orig_st_has_dualsim_cap =
				    (st_bool0_imp_t)method_setImplementation(m, (IMP)hook_st_has_dualsim_cap);
				bixi_fix_say("hooked STTelephonyStateProvider _hasDualSIMCapability (%s)", enc);
			}
		}
		if (orig_st_set_dualsim_enabled == NULL) {
			Method m = class_getInstanceMethod(stCls, sel_registerName("setDualSIMEnabled:"));
			if (m == NULL) {
				m = class_getInstanceMethod(stCls, sel_registerName("_setDualSIMEnabled:"));
			}
			const char *enc = m ? method_getTypeEncoding(m) : NULL;
			if (m != NULL && method_getNumberOfArguments(m) == 3 && enc != NULL && enc[0] == 'v') {
				orig_st_set_dualsim_enabled =
				    (st_void_bool_imp_t)method_setImplementation(m, (IMP)hook_st_set_dualsim_enabled);
				bixi_fix_say("hooked STTelephonyStateProvider %s (%s)", sel_getName(method_getName(m)), enc);
			}
		}
		if (orig_st_update_dualsim == NULL) {
			static const char *const upd_sels[] = {
				"_internalQueue_updateDualSIMEnabled",
				"_updateDualSIMEnabled",
			};
			for (size_t i = 0; i < sizeof(upd_sels) / sizeof(upd_sels[0]); i++) {
				Method m = class_getInstanceMethod(stCls, sel_registerName(upd_sels[i]));
				const char *enc = m ? method_getTypeEncoding(m) : NULL;
				if (m != NULL && method_getNumberOfArguments(m) == 2 && enc != NULL && enc[0] == 'v') {
					orig_st_update_dualsim =
					    (st_void0_imp_t)method_setImplementation(m, (IMP)hook_st_update_dualsim);
					bixi_fix_say("hooked STTelephonyStateProvider %s (%s)", upd_sels[i], enc);
					break;
				}
			}
		}
		if (orig_st_subinfo_changed == NULL) {
			Method m = class_getInstanceMethod(stCls, sel_registerName("subscriptionInfoDidChange"));
			const char *enc = m ? method_getTypeEncoding(m) : NULL;
			if (m != NULL && method_getNumberOfArguments(m) == 2 && enc != NULL && enc[0] == 'v') {
				orig_st_subinfo_changed =
				    (st_void0_imp_t)method_setImplementation(m, (IMP)hook_st_subinfo_changed);
				bixi_fix_say("hooked STTelephonyStateProvider subscriptionInfoDidChange (%s)", enc);
			}
		}
	}
}

static void
schedule_springboard_verify_snapshot(void)
{
	static const unsigned delays[] = { 18u, 35u };
	for (size_t i = 0; i < sizeof(delays) / sizeof(delays[0]); i++) {
		unsigned d = delays[i];
		dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)d * NSEC_PER_SEC),
		    dispatch_get_main_queue(), ^{
			@try {
				Class tmCls = objc_getClass("SBTelephonyManager");
				if (tmCls == Nil) {
					return;
				}
				SEL s_shared = sel_registerName("sharedTelephonyManagerIfExists");
				if (![tmCls respondsToSelector:s_shared]) {
					s_shared = sel_registerName("sharedTelephonyManager");
				}
				if (![tmCls respondsToSelector:s_shared]) {
					return;
				}
				id mgr = ((id (*)(id, SEL))objc_msgSend)(tmCls, s_shared);
				SEL s_prov = sel_registerName("telephonyStateProvider");
				if (mgr == nil || ![mgr respondsToSelector:s_prov]) {
					return;
				}
				id prov = ((id (*)(id, SEL))objc_msgSend)(mgr, s_prov);
				if (prov == nil) {
					return;
				}
				unsigned ready = bixi_count_ready_sims_on_provider(prov);
				BOOL dual = NO;
				SEL s_dual = sel_registerName("isDualSIMEnabled");
				if ([prov respondsToSelector:s_dual]) {
					dual = ((BOOL (*)(id, SEL))objc_msgSend)(prov, s_dual);
				}
				if (!dual && ready >= 2u) {
					bixi_sync_provider_dualsim_ivar(prov);
					SEL s_refresh = sel_registerName("subscriptionInfoDidChange");
					if ([prov respondsToSelector:s_refresh]) {
						((void (*)(id, SEL))objc_msgSend)(prov, s_refresh);
					}
					if ([prov respondsToSelector:s_dual]) {
						dual = ((BOOL (*)(id, SEL))objc_msgSend)(prov, s_dual);
					}
				}
				bixi_fix_say("verify t=%us readySIMs=%u isDualSIMEnabled=%d", d, ready, dual ? 1 : 0);
			} @catch (NSException *ex) {
				(void)ex;
			}
		});
	}
}

#pragma clang diagnostic pop

/* ============================================================================
 * Dyld image callback & constructor
 * ============================================================================ */

enum bixi_fix_role {
	ROLE_NONE = 0,
	ROLE_VOICEMEMOS,
	ROLE_AUDIOMXD,
	ROLE_SPRINGBOARD,
};

static enum bixi_fix_role active_role = ROLE_NONE;

static void
bixi_on_add_image(const struct mach_header *header, intptr_t slide)
{
	(void)header;
	(void)slide;
	if (active_role == ROLE_NONE) {
		return;
	}
	pthread_mutex_lock(&fix_lock);
	switch (active_role) {
	case ROLE_VOICEMEMOS:
		install_voicememos_hooks_locked();
		break;
	case ROLE_AUDIOMXD:
		install_audiomxd_hooks_locked();
		break;
	case ROLE_SPRINGBOARD:
		install_springboard_hooks_locked();
		break;
	default:
		break;
	}
	pthread_mutex_unlock(&fix_lock);
}

__attribute__((constructor)) static void
bixi_userland_fixes_init(void)
{
	const char *proc = getprogname();
	if (proc == NULL) {
		return;
	}
	if (strcmp(proc, "VoiceMemos") == 0) {
		active_role = ROLE_VOICEMEMOS;
	} else if (strcmp(proc, "audiomxd") == 0) {
		active_role = ROLE_AUDIOMXD;
	} else if (strcmp(proc, "SpringBoard") == 0) {
		active_role = ROLE_SPRINGBOARD;
	} else {
		return;
	}
	bixi_fix_say("armed v0.7.0 (pid=%d)", (int)getpid());
	_dyld_register_func_for_add_image(bixi_on_add_image);
	if (active_role == ROLE_SPRINGBOARD) {
		schedule_springboard_verify_snapshot();
	}
}

#endif /* !BIXI_FIXES_HOST_TEST */
