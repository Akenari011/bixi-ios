/*
 * bixi_sync_streams.inc — Native iOS 26 Back Dual Wide Camera (0.5x / 1x) synchronized streams group
 * for Xiaomi MIX Flip 2 (bixi: OVX8000 wide + S5KJN5 ultra-wide).
 *
 * Pure C + Objective-C runtime + CoreFoundation (included by inject_media.c).
 * Implements an ObjC runtime subclass of BWFigCaptureSynchronizedStreamsGroup so CMCapture exposes
 * AVCaptureDeviceTypeBuiltInDualWideCamera ("Back Dual Wide Camera") with native 0.5x / 1x switching
 * in Apple's stock Camera.app, without touching any undocumented arm64e C-vtable PAC discriminators.
 *
 * Stage 5.9 upgrades over Stage 5.6:
 *   1. Exact iOS 26.6.2 (23G90) Primary/Secondary singular & plural selector and key alignment
 *      (verified live via dlsym: PrimaryStreamConfiguration / PrimaryStreamConfigurationSupportedKeys /
 *      PrimaryStream / SecondaryStreamConfigurationByPortType [singular!], plus setPrimaryStream:
 *      secondaryStreamConfigurationByPortType:, setCameraControlsPrimaryStream:,
 *      defaultSynchronizationMaster, synchronizationPrimaryStream, isInvalidated, etc.).
 *   2. Runtime introspection of BWFigCaptureSynchronizedStreamsGroup ivars & methods: logs the real
 *      iOS 26.6.2 class layout once and safely intercepts any unhandled superclass set* OSStatus/void
 *      methods so a NULL underlying _syncGroup never silently returns kFigBaseObjectError_Invalidated.
 *   3. 6-mode self-healing compat prober led by cross-only 48B column-major Extrinsics (Mode 0,
 *      omitting self-entries Back->Back / SuperWide->SuperWide that can trip _getViewAndPoseMatrices),
 *      followed by nested 48B, cross 64B 4x4, flat 48B, no-Extrinsics, and minimal modes.
 *   4. Automatic circuit breaker: if !readOnly Dual Wide bring-up ever exhausts all 6 compat modes
 *      3 consecutive times, trips /private/var/tmp/bixi_dual_wide_tripped and cleanly restarts
 *      cameracaptured (_exit(0)) into rock-solid single-camera 1x mode in <200 ms (zero retry loop,
 *      zero 869 MB jetsam OOM, full first-failure diagnostics preserved in blackbox).
 *
 * Zero proprietary files, zero private symbols hardcoded by address.
 * License: MIT / APSL-2.0
 */

#include <stddef.h>
#include <time.h>

extern void annibale_camera_set_dual_master(uint32_t sensor);

static IMP original_bixi_capture_device_init;
static IMP original_bixi_device_copy_sync_group;
static IMP original_bixi_device_sync_groups;
static IMP original_bixi_device_reset_sync_groups;
static IMP original_bixi_device_copy_prop;
static IMP original_bixi_device_get_prop;
static IMP original_bixi_device_copy_prop_if;
static IMP original_bixi_device_get_prop_if;
static IMP original_bixi_video_sync_group_init;

enum {
	BIXI_COMPAT_CROSS_48B_COL  = 0u,
	BIXI_COMPAT_NESTED_48B_COL = 1u,
	BIXI_COMPAT_CROSS_64B_4X4  = 2u,
	BIXI_COMPAT_FLAT_48B_COL   = 3u,
	BIXI_COMPAT_NO_EXTRINSICS  = 4u,
	BIXI_COMPAT_MINIMAL        = 5u,
	BIXI_COMPAT_MODE_COUNT     = 6u,
};

#define BIXI_DUAL_DISABLE_FLAG "/private/var/tmp/bixi_disable_dual_wide"
#define BIXI_DUAL_TRIPPED_FLAG "/private/var/tmp/bixi_dual_wide_tripped"

static unsigned bixi_locked_compat_mode = BIXI_COMPAT_CROSS_48B_COL;
static bool bixi_compat_mode_locked = false;
static unsigned bixi_vsg_rw_failures = 0u;
static bool bixi_dual_circuit_tripped = false;

struct bixi_sync_syms {
	bool        ready;
	unsigned    dlsym_hits;
	unsigned    fallback_hits;
	CFStringRef port_back;
	CFStringRef port_back_superwide;
	CFStringRef dev_prop_supported_sync_groups;
	CFStringRef prop_active_streams;
	CFStringRef prop_base_zoom_factors;
	CFStringRef prop_base_zoom_by_port;
	CFStringRef prop_cam_view_matrices;
	CFStringRef prop_cam_pose_matrices;
	CFStringRef prop_extrinsics;
	CFStringRef prop_master_config;
	CFStringRef prop_master_config_keys;
	CFStringRef prop_max_slave_tm;
	CFStringRef prop_max_slave_fp;
	CFStringRef prop_max_slave_noskip;
	CFStringRef prop_midframe_sync;
	CFStringRef prop_min_master_slave_ratio;
	CFStringRef prop_raw_pool_reqs;
	CFStringRef prop_supported_streams;
	CFStringRef prop_sync_master;
	CFStringRef prop_zoom_by_port_output;
	CFStringRef mk_master;
	CFStringRef mk_slaves_by_port;
	CFStringRef mk_ae_master;
	CFStringRef mk_af_master;
	CFStringRef mk_awb_master;
	bool        mk_ae_resolved;
	bool        mk_af_resolved;
	bool        mk_awb_resolved;
};

static struct bixi_sync_syms bixi_syms;

static CFStringRef
bixi_sym_cfstr_any_flag(const char *const *names, size_t n, CFStringRef fallback, bool *resolved_out)
{
	for (size_t i = 0; i < n; i++) {
		if (names[i] == NULL) {
			continue;
		}
		CFStringRef *p = (CFStringRef *)dlsym(RTLD_DEFAULT, names[i]);
		if (p != NULL && *p != NULL) {
			bixi_syms.dlsym_hits++;
			if (resolved_out != NULL) *resolved_out = true;
			return *p;
		}
	}
	bixi_syms.fallback_hits++;
	if (resolved_out != NULL) *resolved_out = false;
	return fallback;
}

static CFStringRef
bixi_sym_cfstr_any(const char *const *names, size_t n, CFStringRef fallback)
{
	return bixi_sym_cfstr_any_flag(names, n, fallback, NULL);
}

static CFStringRef
bixi_sym_cfstr_or(const char *name, CFStringRef fallback)
{
	return bixi_sym_cfstr_any_flag(&name, 1u, fallback, NULL);
}

static void
bixi_cfstr_cstr(CFStringRef s, char *buf, size_t sz)
{
	if (sz == 0) return;
	buf[0] = '\0';
	if (s == NULL) {
		snprintf(buf, sz, "(null)");
		return;
	}
	if (!CFStringGetCString(s, buf, (CFIndex)sz, kCFStringEncodingUTF8)) {
		snprintf(buf, sz, "(non-utf8)");
	}
}

static void
bixi_sync_init_syms(void)
{
	if (bixi_syms.ready) {
		return;
	}
	bixi_syms.ready = true;
	(void)dlopen("/System/Library/PrivateFrameworks/CMCaptureCore.framework/CMCaptureCore", RTLD_LAZY | RTLD_GLOBAL);
	(void)dlopen("/System/Library/PrivateFrameworks/CMCapture.framework/CMCapture", RTLD_LAZY | RTLD_GLOBAL);
	(void)dlopen("/System/Library/PrivateFrameworks/CMImaging.framework/CMImaging", RTLD_LAZY | RTLD_GLOBAL);

	bixi_syms.port_back = bixi_sym_cfstr_or("kFigCapturePortType_BackFacingCamera",
	    CFSTR("PortTypeBack"));
	bixi_syms.port_back_superwide = bixi_sym_cfstr_or("kFigCapturePortType_BackFacingSuperWideCamera",
	    CFSTR("PortTypeBackSuperWide"));
	bixi_syms.dev_prop_supported_sync_groups = bixi_sym_cfstr_or(
	    "kFigCaptureDeviceProperty_SupportedSynchronizedStreamsGroups",
	    CFSTR("SupportedSynchronizedStreamsGroups"));
	bixi_syms.prop_active_streams = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_ActiveStreams",
	    CFSTR("ActiveStreams"));
	bixi_syms.prop_base_zoom_factors = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_BaseZoomFactors",
	    CFSTR("BaseZoomFactors"));
	bixi_syms.prop_base_zoom_by_port = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_BaseZoomFactorsByPortType",
	    CFSTR("BaseZoomFactorsByPortType"));
	bixi_syms.prop_cam_view_matrices = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_CameraViewMatricesByPortType",
	    CFSTR("CameraViewMatricesByPortType"));
	bixi_syms.prop_cam_pose_matrices = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_CameraPoseMatricesByPortType",
	    CFSTR("CameraPoseMatricesByPortType"));
	bixi_syms.prop_extrinsics = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_Extrinsics",
	    CFSTR("Extrinsics"));
	{
		static const char *const mc_names[] = {
			"kFigCaptureSynchronizedStreamsGroupProperty_PrimaryStreamConfiguration",
			"kFigCaptureSynchronizedStreamsGroupProperty_MasterConfiguration",
		};
		bixi_syms.prop_master_config = bixi_sym_cfstr_any(mc_names, 2u, CFSTR("PrimaryStreamConfiguration"));
	}
	{
		static const char *const mck_names[] = {
			"kFigCaptureSynchronizedStreamsGroupProperty_PrimaryStreamConfigurationSupportedKeys",
			"kFigCaptureSynchronizedStreamsGroupProperty_MasterConfigurationSupportedKeys",
		};
		bixi_syms.prop_master_config_keys = bixi_sym_cfstr_any(mck_names, 2u,
		    CFSTR("PrimaryStreamConfigurationSupportedKeys"));
	}
	bixi_syms.prop_max_slave_tm = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_MaximumNumberOfEnabledSlaveTimeMachines",
	    CFSTR("MaximumNumberOfEnabledSlaveTimeMachines"));
	bixi_syms.prop_max_slave_fp = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_MaximumNumberOfSlaveStreamsWithFrameProcessingEnabled",
	    CFSTR("MaximumNumberOfSlaveStreamsWithFrameProcessingEnabled"));
	bixi_syms.prop_max_slave_noskip = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_MaximumNumberOfSlaveStreamsWithoutFrameSkipping",
	    CFSTR("MaximumNumberOfSlaveStreamsWithoutFrameSkipping"));
	bixi_syms.prop_midframe_sync = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_MidFrameSynchronizationEnabled",
	    CFSTR("MidFrameSynchronizationEnabled"));
	bixi_syms.prop_min_master_slave_ratio = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_MinimumMasterToSlaveFrameRateRatio",
	    CFSTR("MinimumMasterToSlaveFrameRateRatio"));
	bixi_syms.prop_raw_pool_reqs = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_SensorRawOutputBufferPoolRequirements",
	    CFSTR("SensorRawOutputBufferPoolRequirements"));
	bixi_syms.prop_supported_streams = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_SupportedStreams",
	    CFSTR("SupportedStreams"));
	bixi_syms.prop_sync_master = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_SynchronizationMaster",
	    CFSTR("SynchronizationMaster"));
	bixi_syms.prop_zoom_by_port_output = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_ZoomFactorByPortTypeAndOutput",
	    CFSTR("ZoomFactorByPortTypeAndOutput"));
	{
		static const char *const k_master[] = {
			"kFigCaptureSynchronizedStreamsGroupPrimaryStreamConfigurationKey_PrimaryStream",
			"kFigCaptureSynchronizedStreamsGroupPrimaryStreamConfigurationKey_PrimaryStreamPortType",
			"kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_Master",
			"kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_MasterPortType",
		};
		bixi_syms.mk_master = bixi_sym_cfstr_any(k_master, 4u, CFSTR("PrimaryStream"));
	}
	{
		static const char *const k_slaves[] = {
			"kFigCaptureSynchronizedStreamsGroupPrimaryStreamConfigurationKey_SecondaryStreamConfigurationByPortType",
			"kFigCaptureSynchronizedStreamsGroupPrimaryStreamConfigurationKey_SecondaryStreamConfigurationsByPortType",
			"kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_SlaveConfigurationByPortType",
			"kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_SlaveConfigurationsByPortType",
		};
		bixi_syms.mk_slaves_by_port = bixi_sym_cfstr_any(k_slaves, 4u,
		    CFSTR("SecondaryStreamConfigurationByPortType"));
	}
	{
		static const char *const k_ae[] = {
			"kFigCaptureSynchronizedStreamsGroupPrimaryStreamConfigurationKey_AutoExposureControlPrimaryStream",
			"kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_AutoExposureControlMaster",
		};
		bixi_syms.mk_ae_master = bixi_sym_cfstr_any_flag(k_ae, 2u, CFSTR("AutoExposureControlPrimaryStream"),
		    &bixi_syms.mk_ae_resolved);
	}
	{
		static const char *const k_af[] = {
			"kFigCaptureSynchronizedStreamsGroupPrimaryStreamConfigurationKey_AutoFocusControlPrimaryStream",
			"kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_AutoFocusControlMaster",
		};
		bixi_syms.mk_af_master = bixi_sym_cfstr_any_flag(k_af, 2u, CFSTR("AutoFocusControlPrimaryStream"),
		    &bixi_syms.mk_af_resolved);
	}
	{
		static const char *const k_awb[] = {
			"kFigCaptureSynchronizedStreamsGroupPrimaryStreamConfigurationKey_AutoWhiteBalanceControlPrimaryStream",
			"kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_AutoWhiteBalanceControlMaster",
		};
		bixi_syms.mk_awb_master = bixi_sym_cfstr_any_flag(k_awb, 2u, CFSTR("AutoWhiteBalanceControlPrimaryStream"),
		    &bixi_syms.mk_awb_resolved);
	}
}

struct bixi_sync_state {
	pthread_mutex_t lock;
	bool            invalidated;
	unsigned        compat_mode;             /* BIXI_COMPAT_* */
	id              wide_stream;             /* non-owning BWFigCaptureStream (owned by device->_streams) */
	id              ultra_stream;            /* non-owning BWFigCaptureStream (owned by device->_streams) */
	id              sync_master;             /* non-owning BWFigCaptureStream */
	CFArrayRef      streams;                 /* @[wide_stream, ultra_stream] */
	CFArrayRef      active_streams;          /* current active BWFigCaptureStream array */
	CFArrayRef      supported_fig_streams;   /* @[wide._stream, ultra._stream] */
	CFArrayRef      active_fig_streams;      /* current active figCaptureStream array */
	CFDictionaryRef supported_props;         /* SupportedPropertiesDictionary */
	CFDictionaryRef base_zoom_by_port;       /* { BackSuperWide: 1.0, Back: 2.0 } */
	CFDictionaryRef cam_matrices_by_port;    /* { Back: 64B eye4x4, BackSuperWide: 64B eye4x4 } */
	CFDictionaryRef extrinsics_cross_48;     /* { Back: {SW:48B}, SW: {Back:48B} } col-major (no self) */
	CFDictionaryRef extrinsics_nested_48;    /* { Back: {Back:48B, SW:48B}, SW: {Back:48B, SW:48B} } col-major */
	CFDictionaryRef extrinsics_cross_64;     /* { Back: {SW:64B}, SW: {Back:64B} } 4x4 eye */
	CFDictionaryRef extrinsics_flat_48;      /* { Back: 48B, SW: 48B } col-major */
	CFArrayRef      master_config_keys;      /* supported PrimaryStreamConfiguration keys */
	CFDictionaryRef master_config;           /* latest PrimaryStreamConfiguration dict */
	CFDictionaryRef raw_pool_reqs;           /* SensorRawOutputBufferPoolRequirements */
	CFNumberRef     num_zero;
	CFNumberRef     num_one;
	uint32_t        last_master_sensor;
	unsigned        trace_logged;
	unsigned        unknown_logged;
};

static Class bixi_sync_group_cls;
static ptrdiff_t bixi_sync_state_offset = -1;
static pthread_mutex_t bixi_dev_map_lock = PTHREAD_MUTEX_INITIALIZER;

struct bixi_dev_sync_entry {
	id         device;
	id         group;       /* owned (+1 retain) */
	CFArrayRef group_array; /* owned (+1 retain): @[group] */
};
static struct bixi_dev_sync_entry bixi_dev_sync_map[4];

static void
bixi_dev_map_store(id device, id group, CFArrayRef arr)
{
	pthread_mutex_lock(&bixi_dev_map_lock);
	int slot = -1;
	for (int i = 0; i < 4; i++) {
		if (bixi_dev_sync_map[i].device == device) {
			slot = i;
			break;
		}
		if (slot < 0 && bixi_dev_sync_map[i].device == nil) {
			slot = i;
		}
	}
	if (slot < 0) {
		slot = 0;
	}
	if (bixi_dev_sync_map[slot].group_array != NULL) {
		CFRelease(bixi_dev_sync_map[slot].group_array);
	}
	if (bixi_dev_sync_map[slot].group != nil) {
		CFRelease((CFTypeRef)bixi_dev_sync_map[slot].group);
	}
	bixi_dev_sync_map[slot].device = device;
	bixi_dev_sync_map[slot].group = (id)CFRetain((CFTypeRef)group);
	bixi_dev_sync_map[slot].group_array = (CFArrayRef)CFRetain(arr);
	pthread_mutex_unlock(&bixi_dev_map_lock);
}

static id
bixi_dev_map_lookup_group(id device)
{
	id res = nil;
	pthread_mutex_lock(&bixi_dev_map_lock);
	for (int i = 0; i < 4; i++) {
		if (bixi_dev_sync_map[i].device == device) {
			res = bixi_dev_sync_map[i].group;
			break;
		}
	}
	pthread_mutex_unlock(&bixi_dev_map_lock);
	return res;
}

static CFArrayRef
bixi_dev_map_lookup_array(id device)
{
	CFArrayRef res = NULL;
	pthread_mutex_lock(&bixi_dev_map_lock);
	for (int i = 0; i < 4; i++) {
		if (bixi_dev_sync_map[i].device == device) {
			res = bixi_dev_sync_map[i].group_array;
			break;
		}
	}
	pthread_mutex_unlock(&bixi_dev_map_lock);
	return res;
}

static inline struct bixi_sync_state *
bixi_sync_get_state(id self)
{
	if (self == nil || bixi_sync_state_offset < 0) {
		return NULL;
	}
	if (bixi_sync_group_cls == NULL || object_getClass(self) != bixi_sync_group_cls) {
		return NULL;
	}
	return *(struct bixi_sync_state **)((char *)self + bixi_sync_state_offset);
}

static inline void
bixi_sync_set_state(id self, struct bixi_sync_state *st)
{
	if (self != nil && bixi_sync_state_offset >= 0) {
		*(struct bixi_sync_state **)((char *)self + bixi_sync_state_offset) = st;
	}
}

static void
bixi_set_super_ivar_ptr(id obj, const char *name, void *val)
{
	if (obj == nil) return;
	Ivar iv = class_getInstanceVariable(object_getClass(obj), name);
	if (iv != NULL) {
		*(void **)((char *)obj + ivar_getOffset(iv)) = val;
	}
}

static void
bixi_set_super_ivar_bool(id obj, const char *name, bool val)
{
	if (obj == nil) return;
	Ivar iv = class_getInstanceVariable(object_getClass(obj), name);
	if (iv != NULL) {
		*(bool *)((char *)obj + ivar_getOffset(iv)) = val;
	}
}

static CFTypeRef
bixi_bw_stream_fig(id bw_stream)
{
	if (bw_stream == nil) {
		return NULL;
	}
	Class cls = object_getClass(bw_stream);
	if (cls != NULL) {
		Ivar iv = class_getInstanceVariable(cls, "_stream");
		if (iv != NULL) {
			return *(CFTypeRef *)((const char *)bw_stream + ivar_getOffset(iv));
		}
	}
	SEL sel = sel_registerName("figCaptureStream");
	if (cls != NULL && class_respondsToSelector(cls, sel)) {
		return ((CFTypeRef (*)(id, SEL))objc_msgSend)(bw_stream, sel);
	}
	return NULL;
}

static CFStringRef
bixi_bw_stream_port(id bw_stream)
{
	if (bw_stream == nil) {
		return NULL;
	}
	return ((CFStringRef (*)(id, SEL))objc_msgSend)(bw_stream, sel_registerName("portType"));
}

static bool
bixi_str_eq(CFStringRef a, CFStringRef b)
{
	return a != NULL && b != NULL && CFEqual(a, b);
}

static uint32_t
bixi_sensor_for_bw_stream(id bw_stream)
{
	CFStringRef pt = bixi_bw_stream_port(bw_stream);
	if (pt == NULL) {
		return 0u;
	}
	if (bixi_str_eq(pt, bixi_syms.port_back) || CFEqual(pt, CFSTR("PortTypeBack"))) {
		return 1u;
	}
	if (bixi_str_eq(pt, bixi_syms.port_back_superwide) || CFEqual(pt, CFSTR("PortTypeBackSuperWide"))) {
		return 3u;
	}
	return 0u;
}

static uint32_t
bixi_sensor_for_fig_stream(const struct bixi_sync_state *st, CFTypeRef fig)
{
	if (st == NULL || fig == NULL) {
		return 0u;
	}
	if (fig == bixi_bw_stream_fig(st->wide_stream)) {
		return 1u;
	}
	if (fig == bixi_bw_stream_fig(st->ultra_stream)) {
		return 3u;
	}
	return 0u;
}

static CFArrayRef
bixi_make_fig_stream_array(CFArrayRef bw_streams)
{
	if (bw_streams == NULL) {
		return CFArrayCreate(NULL, NULL, 0, &kCFTypeArrayCallBacks);
	}
	CFIndex n = CFArrayGetCount(bw_streams);
	const void *tmp[4];
	CFIndex out_n = 0;
	for (CFIndex i = 0; i < n && out_n < 4; i++) {
		id s = (id)CFArrayGetValueAtIndex(bw_streams, i);
		CFTypeRef fig = bixi_bw_stream_fig(s);
		if (fig != NULL) {
			tmp[out_n++] = fig;
		}
	}
	return CFArrayCreate(NULL, tmp, out_n, &kCFTypeArrayCallBacks);
}

static void
bixi_dict_put_prop(CFMutableDictionaryRef all, CFStringRef key, const char *type_name, const char *access)
{
	if (key == NULL) {
		return;
	}
	CFMutableDictionaryRef entry = CFDictionaryCreateMutable(NULL, 2,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CFStringRef t = CFStringCreateWithCString(NULL, type_name, kCFStringEncodingUTF8);
	CFStringRef a = CFStringCreateWithCString(NULL, access, kCFStringEncodingUTF8);
	CFDictionarySetValue(entry, CFSTR("PropertyType"), t);
	CFDictionarySetValue(entry, CFSTR("ReadWriteStatus"), a);
	CFDictionarySetValue(all, key, entry);
	CFRelease(t);
	CFRelease(a);
	CFRelease(entry);
}

/* Cross-camera-only nested extrinsics: { Back: { BackSuperWide: mat }, BackSuperWide: { Back: mat } } */
static CFDictionaryRef
bixi_make_cross_extrinsics(CFDataRef mat_data)
{
	CFMutableDictionaryRef ext = CFDictionaryCreateMutable(NULL, 2,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CFMutableDictionaryRef sub_w = CFDictionaryCreateMutable(NULL, 1,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CFMutableDictionaryRef sub_u = CFDictionaryCreateMutable(NULL, 1,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CFDictionarySetValue(sub_w, bixi_syms.port_back_superwide, mat_data);
	CFDictionarySetValue(sub_u, bixi_syms.port_back, mat_data);
	CFDictionarySetValue(ext, bixi_syms.port_back, sub_w);
	CFDictionarySetValue(ext, bixi_syms.port_back_superwide, sub_u);
	CFRelease(sub_w);
	CFRelease(sub_u);
	return ext;
}

/* Nested extrinsics including self-entries: { Back: {Back:mat, SW:mat}, SW: {Back:mat, SW:mat} } */
static CFDictionaryRef
bixi_make_nested_extrinsics(CFDataRef mat_data)
{
	CFMutableDictionaryRef ext = CFDictionaryCreateMutable(NULL, 2,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CFMutableDictionaryRef sub_w = CFDictionaryCreateMutable(NULL, 2,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CFMutableDictionaryRef sub_u = CFDictionaryCreateMutable(NULL, 2,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CFDictionarySetValue(sub_w, bixi_syms.port_back, mat_data);
	CFDictionarySetValue(sub_w, bixi_syms.port_back_superwide, mat_data);
	CFDictionarySetValue(sub_u, bixi_syms.port_back, mat_data);
	CFDictionarySetValue(sub_u, bixi_syms.port_back_superwide, mat_data);
	CFDictionarySetValue(ext, bixi_syms.port_back, sub_w);
	CFDictionarySetValue(ext, bixi_syms.port_back_superwide, sub_u);
	CFRelease(sub_w);
	CFRelease(sub_u);
	return ext;
}

static void
bixi_arr_add_unique_str(CFMutableArrayRef arr, CFStringRef s)
{
	if (arr == NULL || s == NULL) return;
	CFIndex n = CFArrayGetCount(arr);
	for (CFIndex i = 0; i < n; i++) {
		CFStringRef cur = (CFStringRef)CFArrayGetValueAtIndex(arr, i);
		if (cur != NULL && CFEqual(cur, s)) {
			return;
		}
	}
	CFArrayAppendValue(arr, s);
}

static void
bixi_sync_switch_master_sensor(struct bixi_sync_state *st, uint32_t sensor, const char *reason)
{
	if (sensor != 1u && sensor != 3u) {
		return;
	}
	if (st->last_master_sensor != sensor) {
		st->last_master_sensor = sensor;
		say("annibale: syncgroup: master -> %s (sensor=%u, via %s)\n",
		    sensor == 3u ? "BackSuperWide (0.5x)" : "Back (1x)", sensor, reason);
	}
	annibale_camera_set_dual_master(sensor);
}

static struct bixi_sync_state *
bixi_sync_state_create(id wide_stream, id ultra_stream)
{
	struct bixi_sync_state *st = calloc(1, sizeof(*st));
	if (st == NULL) {
		return NULL;
	}
	pthread_mutex_init(&st->lock, NULL);
	st->compat_mode = bixi_locked_compat_mode;
	st->wide_stream = wide_stream;
	st->ultra_stream = ultra_stream;
	st->sync_master = wide_stream;
	st->last_master_sensor = 1u;

	const void *both[2] = { wide_stream, ultra_stream };
	st->streams = CFArrayCreate(NULL, both, 2, &kCFTypeArrayCallBacks);
	st->active_streams = CFArrayCreateCopy(NULL, st->streams);
	st->supported_fig_streams = bixi_make_fig_stream_array(st->streams);
	st->active_fig_streams = CFArrayCreateCopy(NULL, st->supported_fig_streams);

	/* SupportedPropertiesDictionary */
	CFMutableDictionaryRef sp = CFDictionaryCreateMutable(NULL, 20,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	bixi_dict_put_prop(sp, bixi_syms.prop_active_streams, "Collection", "ReadWrite");
	bixi_dict_put_prop(sp, bixi_syms.prop_base_zoom_factors, "Collection", "ReadOnly");
	bixi_dict_put_prop(sp, bixi_syms.prop_base_zoom_by_port, "Collection", "ReadOnly");
	bixi_dict_put_prop(sp, bixi_syms.prop_cam_view_matrices, "Collection", "ReadOnly");
	bixi_dict_put_prop(sp, bixi_syms.prop_cam_pose_matrices, "Collection", "ReadOnly");
	bixi_dict_put_prop(sp, bixi_syms.prop_extrinsics, "Collection", "ReadOnly");
	bixi_dict_put_prop(sp, bixi_syms.prop_master_config, "Collection", "ReadWrite");
	bixi_dict_put_prop(sp, bixi_syms.prop_master_config_keys, "Collection", "ReadOnly");
	bixi_dict_put_prop(sp, bixi_syms.prop_max_slave_tm, "Number", "ReadWrite");
	bixi_dict_put_prop(sp, bixi_syms.prop_max_slave_fp, "Number", "ReadWrite");
	bixi_dict_put_prop(sp, bixi_syms.prop_max_slave_noskip, "Number", "ReadWrite");
	bixi_dict_put_prop(sp, bixi_syms.prop_midframe_sync, "Boolean", "ReadWrite");
	bixi_dict_put_prop(sp, bixi_syms.prop_min_master_slave_ratio, "Number", "ReadWrite");
	bixi_dict_put_prop(sp, bixi_syms.prop_raw_pool_reqs, "Collection", "ReadOnly");
	bixi_dict_put_prop(sp, bixi_syms.prop_supported_streams, "Collection", "ReadOnly");
	bixi_dict_put_prop(sp, bixi_syms.prop_sync_master, "Object", "ReadWrite");
	st->supported_props = sp;

	/* BaseZoomFactorsByPortType: 1.0x for BackSuperWide (0.5x UI), 2.0x for Back (1x UI) */
	CFMutableDictionaryRef bz = CFDictionaryCreateMutable(NULL, 2,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	float z_ultra = 1.0f, z_wide = 2.0f;
	CFNumberRef n_ultra = CFNumberCreate(NULL, kCFNumberFloat32Type, &z_ultra);
	CFNumberRef n_wide = CFNumberCreate(NULL, kCFNumberFloat32Type, &z_wide);
	CFDictionarySetValue(bz, bixi_syms.port_back_superwide, n_ultra);
	CFDictionarySetValue(bz, bixi_syms.port_back, n_wide);
	CFRelease(n_ultra);
	CFRelease(n_wide);
	st->base_zoom_by_port = bz;

	/* 64-byte 4x4 float identity (CameraView/Pose matrices + fallback Extrinsics Mode 2) */
	static const float eye4x4[16] = {
		1.0f, 0.0f, 0.0f, 0.0f,
		0.0f, 1.0f, 0.0f, 0.0f,
		0.0f, 0.0f, 1.0f, 0.0f,
		0.0f, 0.0f, 0.0f, 1.0f,
	};
	CFDataRef eye4_data = CFDataCreate(NULL, (const UInt8 *)eye4x4, sizeof(eye4x4));
	CFMutableDictionaryRef mats = CFDictionaryCreateMutable(NULL, 2,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CFDictionarySetValue(mats, bixi_syms.port_back, eye4_data);
	CFDictionarySetValue(mats, bixi_syms.port_back_superwide, eye4_data);
	st->cam_matrices_by_port = mats;
	st->extrinsics_cross_64 = bixi_make_cross_extrinsics(eye4_data);
	CFRelease(eye4_data);

	/*
	 * 48-byte column-major matrix_float4x3 identity per Apple AVCameraCalibrationData / CMCapture:
	 *   col0=(1,0,0), col1=(0,1,0), col2=(0,0,1), col3=(tx=0,ty=0,tz=0).
	 * det(R) = +1.0 (non-singular; avoids matrix-inversion failure in _getViewAndPoseMatrices).
	 */
	static const float eye4x3_col[12] = {
		1.0f, 0.0f, 0.0f,
		0.0f, 1.0f, 0.0f,
		0.0f, 0.0f, 1.0f,
		0.0f, 0.0f, 0.0f,
	};
	CFDataRef eye4x3_data = CFDataCreate(NULL, (const UInt8 *)eye4x3_col, sizeof(eye4x3_col));
	st->extrinsics_cross_48 = bixi_make_cross_extrinsics(eye4x3_data);
	st->extrinsics_nested_48 = bixi_make_nested_extrinsics(eye4x3_data);
	CFMutableDictionaryRef flat = CFDictionaryCreateMutable(NULL, 2,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CFDictionarySetValue(flat, bixi_syms.port_back, eye4x3_data);
	CFDictionarySetValue(flat, bixi_syms.port_back_superwide, eye4x3_data);
	st->extrinsics_flat_48 = flat;
	CFRelease(eye4x3_data);

	/* PrimaryStreamConfigurationSupportedKeys: exact resolved iOS 26.6.2 singular keys only */
	CFMutableArrayRef mkeys = CFArrayCreateMutable(NULL, 8, &kCFTypeArrayCallBacks);
	bixi_arr_add_unique_str(mkeys, bixi_syms.mk_master);
	bixi_arr_add_unique_str(mkeys, bixi_syms.mk_slaves_by_port);
	if (bixi_syms.mk_ae_resolved) bixi_arr_add_unique_str(mkeys, bixi_syms.mk_ae_master);
	if (bixi_syms.mk_af_resolved) bixi_arr_add_unique_str(mkeys, bixi_syms.mk_af_master);
	if (bixi_syms.mk_awb_resolved) bixi_arr_add_unique_str(mkeys, bixi_syms.mk_awb_master);
	st->master_config_keys = mkeys;

	st->master_config = CFDictionaryCreate(NULL, NULL, NULL, 0,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);

	/* Right-sized SensorRawOutputBufferPoolRequirements (keep cameracaptured well under 152 MB jetsam) */
	CFMutableDictionaryRef rp = CFDictionaryCreateMutable(NULL, 6,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	int32_t v_cnt = 2, v_w = 1920, v_h = 1440, v_al = 64, v_pf = 0x42475241;
	CFNumberRef nc = CFNumberCreate(NULL, kCFNumberSInt32Type, &v_cnt);
	CFNumberRef nw = CFNumberCreate(NULL, kCFNumberSInt32Type, &v_w);
	CFNumberRef nh = CFNumberCreate(NULL, kCFNumberSInt32Type, &v_h);
	CFNumberRef na = CFNumberCreate(NULL, kCFNumberSInt32Type, &v_al);
	CFNumberRef np = CFNumberCreate(NULL, kCFNumberSInt32Type, &v_pf);
	CFDictionarySetValue(rp, CFSTR("MinimumBufferCount"), nc);
	CFDictionarySetValue(rp, CFSTR("Width"), nw);
	CFDictionarySetValue(rp, CFSTR("Height"), nh);
	CFDictionarySetValue(rp, CFSTR("BytesPerRowAlignment"), na);
	CFDictionarySetValue(rp, CFSTR("PlaneAlignment"), na);
	CFDictionarySetValue(rp, CFSTR("PixelFormatType"), np);
	CFRelease(nc);
	CFRelease(nw);
	CFRelease(nh);
	CFRelease(na);
	CFRelease(np);
	st->raw_pool_reqs = rp;

	int32_t zero = 0, one = 1;
	st->num_zero = CFNumberCreate(NULL, kCFNumberSInt32Type, &zero);
	st->num_one = CFNumberCreate(NULL, kCFNumberSInt32Type, &one);
	return st;
}

static void
bixi_sync_populate_super_ivars(id grp, struct bixi_sync_state *st)
{
	/* Mirror into inherited BWFigCaptureSynchronizedStreamsGroup ivars (non-retaining; cleared in dealloc) */
	bixi_set_super_ivar_ptr(grp, "_streams", (void *)st->streams);
	bixi_set_super_ivar_ptr(grp, "_activeStreams", (void *)st->active_streams);
	bixi_set_super_ivar_ptr(grp, "_synchronizationMaster", (void *)st->sync_master);
	bixi_set_super_ivar_ptr(grp, "_defaultSynchronizationMaster", (void *)st->wide_stream);
	bixi_set_super_ivar_ptr(grp, "_synchronizationPrimaryStream", (void *)st->sync_master);
	bixi_set_super_ivar_ptr(grp, "_defaultSynchronizationPrimaryStream", (void *)st->wide_stream);
	bixi_set_super_ivar_ptr(grp, "_supportedProperties", (void *)st->supported_props);
	bixi_set_super_ivar_bool(grp, "_synchronizationMasterIsConfigurable", true);
	bixi_set_super_ivar_bool(grp, "_stopSupported", false);
	bixi_set_super_ivar_bool(grp, "_invalidated", false);
}

static void
bixi_sync_dealloc(id self, SEL sel)
{
	/* Clear mirrored superclass ivars before calling super dealloc so superclass does not over-release */
	bixi_set_super_ivar_ptr(self, "_streams", NULL);
	bixi_set_super_ivar_ptr(self, "_activeStreams", NULL);
	bixi_set_super_ivar_ptr(self, "_synchronizationMaster", NULL);
	bixi_set_super_ivar_ptr(self, "_defaultSynchronizationMaster", NULL);
	bixi_set_super_ivar_ptr(self, "_synchronizationPrimaryStream", NULL);
	bixi_set_super_ivar_ptr(self, "_defaultSynchronizationPrimaryStream", NULL);
	bixi_set_super_ivar_ptr(self, "_supportedProperties", NULL);
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st != NULL) {
		bixi_sync_set_state(self, NULL);
		if (st->streams) CFRelease(st->streams);
		if (st->active_streams) CFRelease(st->active_streams);
		if (st->supported_fig_streams) CFRelease(st->supported_fig_streams);
		if (st->active_fig_streams) CFRelease(st->active_fig_streams);
		if (st->supported_props) CFRelease(st->supported_props);
		if (st->base_zoom_by_port) CFRelease(st->base_zoom_by_port);
		if (st->cam_matrices_by_port) CFRelease(st->cam_matrices_by_port);
		if (st->extrinsics_cross_48) CFRelease(st->extrinsics_cross_48);
		if (st->extrinsics_nested_48) CFRelease(st->extrinsics_nested_48);
		if (st->extrinsics_cross_64) CFRelease(st->extrinsics_cross_64);
		if (st->extrinsics_flat_48) CFRelease(st->extrinsics_flat_48);
		if (st->master_config_keys) CFRelease(st->master_config_keys);
		if (st->master_config) CFRelease(st->master_config);
		if (st->raw_pool_reqs) CFRelease(st->raw_pool_reqs);
		if (st->num_zero) CFRelease(st->num_zero);
		if (st->num_one) CFRelease(st->num_one);
		pthread_mutex_destroy(&st->lock);
		free(st);
	}
	struct objc_super sup = { self, class_getSuperclass(bixi_sync_group_cls) };
	((void (*)(struct objc_super *, SEL))objc_msgSendSuper)(&sup, sel);
}

static id
bixi_sync_streams(id self, __unused SEL sel)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	return st != NULL ? (id)st->streams : nil;
}

static id
bixi_sync_active_streams(id self, __unused SEL sel)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL) return nil;
	pthread_mutex_lock(&st->lock);
	id res = (id)st->active_streams;
	pthread_mutex_unlock(&st->lock);
	return res;
}

static id
bixi_sync_master(id self, __unused SEL sel)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	return st != NULL ? st->sync_master : nil;
}

static id
bixi_sync_default_master(id self, __unused SEL sel)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	return st != NULL ? st->wide_stream : nil;
}

static void
bixi_sync_set_master_prop(id self, __unused SEL sel, id master)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL || master == nil) return;
	pthread_mutex_lock(&st->lock);
	st->sync_master = master;
	bixi_set_super_ivar_ptr(self, "_synchronizationMaster", (void *)master);
	bixi_set_super_ivar_ptr(self, "_synchronizationPrimaryStream", (void *)master);
	uint32_t s = bixi_sensor_for_bw_stream(master);
	pthread_mutex_unlock(&st->lock);
	if (s != 0u) {
		bixi_sync_switch_master_sensor(st, s, "setSynchronizationMaster");
	}
}

static BOOL
bixi_sync_master_configurable(__unused id self, __unused SEL sel)
{
	return YES;
}

static BOOL
bixi_sync_stop_supported(__unused id self, __unused SEL sel)
{
	return NO;
}

static BOOL
bixi_sync_is_invalidated(__unused id self, __unused SEL sel)
{
	return NO;
}

static int
bixi_sync_stop(__unused id self, __unused SEL sel)
{
	return 0;
}

static void
bixi_sync_invalidate(id self, __unused SEL sel)
{
	/* Soft reset only: the same singleton AnnibaleSyncStreamsGroup is reused across sessions. */
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st != NULL) {
		pthread_mutex_lock(&st->lock);
		st->invalidated = false;
		st->sync_master = st->wide_stream;
		bixi_set_super_ivar_ptr(self, "_synchronizationMaster", (void *)st->wide_stream);
		bixi_set_super_ivar_ptr(self, "_synchronizationPrimaryStream", (void *)st->wide_stream);
		pthread_mutex_unlock(&st->lock);
		bixi_sync_switch_master_sensor(st, 1u, "invalidate");
	}
}

static void *
bixi_sync_fig_obj(__unused id self, __unused SEL sel)
{
	return NULL;
}

static id
bixi_sync_supported_props(id self, __unused SEL sel)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	return st != NULL ? (id)st->supported_props : nil;
}

static id
bixi_sync_base_zoom_dict(id self, __unused SEL sel)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	return st != NULL ? (id)st->base_zoom_by_port : nil;
}

static id
bixi_sync_cam_matrices_dict(id self, __unused SEL sel)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	return st != NULL ? (id)st->cam_matrices_by_port : nil;
}

/* Safe arm64/arm64e fixed-arg trampolines for any unhandled iOS 26 superclass set* methods */
static int
bixi_sync_unhandled_ret_zero(__unused id self, SEL sel, __unused void *a0, __unused void *a1,
    __unused void *a2, __unused void *a3)
{
	static unsigned logged;
	if (logged < 32u) {
		logged++;
		say("annibale: syncgroup: auto-handled super int method '%s' -> 0\n", sel_getName(sel));
	}
	return 0;
}

static void
bixi_sync_unhandled_ret_void(__unused id self, SEL sel, __unused void *a0, __unused void *a1,
    __unused void *a2, __unused void *a3)
{
	static unsigned logged;
	if (logged < 32u) {
		logged++;
		say("annibale: syncgroup: auto-handled super void method '%s'\n", sel_getName(sel));
	}
}

static void
bixi_sync_trace_prop(struct bixi_sync_state *st, const char *op, CFStringRef key, int err, bool has_val)
{
	if (st == NULL || st->trace_logged >= 96u) {
		return;
	}
	char kbuf[96];
	bixi_cfstr_cstr(key, kbuf, sizeof(kbuf));
	st->trace_logged++;
	say("annibale: syncgroup: %s '%s' [m%u] -> err=%d val=%d\n",
	    op, kbuf, st->compat_mode, err, has_val ? 1 : 0);
}

static CFTypeRef
bixi_sync_lookup_prop(struct bixi_sync_state *st, CFStringRef key, int *err)
{
	if (err != NULL) *err = 0;
	if (st == NULL || key == NULL) {
		if (err != NULL) *err = -12780;
		return NULL;
	}
	if (CFEqual(key, CFSTR("SupportedPropertiesDictionary"))) {
		return st->supported_props;
	}
	if (bixi_str_eq(key, bixi_syms.prop_active_streams) || CFEqual(key, CFSTR("ActiveStreams"))) {
		return st->active_fig_streams;
	}
	if (bixi_str_eq(key, bixi_syms.prop_supported_streams) || CFEqual(key, CFSTR("SupportedStreams"))) {
		return st->supported_fig_streams;
	}
	if (bixi_str_eq(key, bixi_syms.prop_sync_master) || CFEqual(key, CFSTR("SynchronizationMaster"))) {
		return bixi_bw_stream_fig(st->sync_master);
	}
	if (bixi_str_eq(key, bixi_syms.prop_base_zoom_by_port) ||
	    bixi_str_eq(key, bixi_syms.prop_base_zoom_factors) ||
	    CFEqual(key, CFSTR("BaseZoomFactorsByPortType")) ||
	    CFEqual(key, CFSTR("BaseZoomFactors"))) {
		return st->base_zoom_by_port;
	}
	if (bixi_str_eq(key, bixi_syms.prop_cam_view_matrices) ||
	    bixi_str_eq(key, bixi_syms.prop_cam_pose_matrices) ||
	    CFEqual(key, CFSTR("CameraViewMatricesByPortType")) ||
	    CFEqual(key, CFSTR("CameraPoseMatricesByPortType"))) {
		return st->cam_matrices_by_port;
	}
	if (bixi_str_eq(key, bixi_syms.prop_extrinsics) || CFEqual(key, CFSTR("Extrinsics"))) {
		if (st->compat_mode == BIXI_COMPAT_CROSS_48B_COL) {
			return st->extrinsics_cross_48;
		}
		if (st->compat_mode == BIXI_COMPAT_NESTED_48B_COL) {
			return st->extrinsics_nested_48;
		}
		if (st->compat_mode == BIXI_COMPAT_CROSS_64B_4X4) {
			return st->extrinsics_cross_64;
		}
		if (st->compat_mode == BIXI_COMPAT_FLAT_48B_COL) {
			return st->extrinsics_flat_48;
		}
		if (err != NULL) *err = -12783;
		return NULL;
	}
	if (bixi_str_eq(key, bixi_syms.prop_master_config_keys) ||
	    CFEqual(key, CFSTR("MasterConfigurationSupportedKeys")) ||
	    CFEqual(key, CFSTR("PrimaryStreamConfigurationSupportedKeys"))) {
		if (st->compat_mode == BIXI_COMPAT_MINIMAL) {
			if (err != NULL) *err = -12783;
			return NULL;
		}
		return st->master_config_keys;
	}
	if (bixi_str_eq(key, bixi_syms.prop_master_config) ||
	    CFEqual(key, CFSTR("MasterConfiguration")) ||
	    CFEqual(key, CFSTR("PrimaryStreamConfiguration"))) {
		return st->master_config;
	}
	if (bixi_str_eq(key, bixi_syms.prop_min_master_slave_ratio) ||
	    CFEqual(key, CFSTR("MinimumMasterToSlaveFrameRateRatio"))) {
		return st->num_one;
	}
	if (bixi_str_eq(key, bixi_syms.prop_max_slave_tm) ||
	    bixi_str_eq(key, bixi_syms.prop_max_slave_fp) ||
	    bixi_str_eq(key, bixi_syms.prop_max_slave_noskip) ||
	    CFEqual(key, CFSTR("MaximumNumberOfEnabledSlaveTimeMachines")) ||
	    CFEqual(key, CFSTR("MaximumNumberOfSlaveStreamsWithFrameProcessingEnabled")) ||
	    CFEqual(key, CFSTR("MaximumNumberOfSlaveStreamsWithoutFrameSkipping"))) {
		return st->num_zero;
	}
	if (bixi_str_eq(key, bixi_syms.prop_midframe_sync) ||
	    CFEqual(key, CFSTR("MidFrameSynchronizationEnabled"))) {
		return kCFBooleanFalse;
	}
	if (bixi_str_eq(key, bixi_syms.prop_raw_pool_reqs) ||
	    CFEqual(key, CFSTR("SensorRawOutputBufferPoolRequirements"))) {
		return st->raw_pool_reqs;
	}
	if (st->unknown_logged < 24u) {
		char kbuf[96];
		st->unknown_logged++;
		bixi_cfstr_cstr(key, kbuf, sizeof(kbuf));
		say("annibale: syncgroup: unhandled prop '%s'\n", kbuf);
	}
	if (err != NULL) *err = -12783;
	return NULL;
}

static id
bixi_sync_copy_property(id self, __unused SEL sel, CFStringRef key, int *err)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL) {
		if (err != NULL) *err = -12783;
		return nil;
	}
	int local_err = 0;
	pthread_mutex_lock(&st->lock);
	CFTypeRef v = bixi_sync_lookup_prop(st, key, &local_err);
	if (v != NULL) {
		CFRetain(v);
	}
	bixi_sync_trace_prop(st, "copyProp", key, local_err, v != NULL);
	pthread_mutex_unlock(&st->lock);
	if (err != NULL) *err = local_err;
	return (id)v;
}

static id
bixi_sync_copy_property_if(id self, SEL sel, CFStringRef key, int *err)
{
	int local_err = 0;
	id res = bixi_sync_copy_property(self, sel, key, &local_err);
	if (err != NULL) {
		*err = (local_err == -12783) ? 0 : local_err;
	}
	return res;
}

static id
bixi_sync_get_property(id self, __unused SEL sel, CFStringRef key, int *err)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL) {
		if (err != NULL) *err = -12783;
		return nil;
	}
	int local_err = 0;
	pthread_mutex_lock(&st->lock);
	CFTypeRef v = bixi_sync_lookup_prop(st, key, &local_err);
	bixi_sync_trace_prop(st, "getProp", key, local_err, v != NULL);
	pthread_mutex_unlock(&st->lock);
	if (err != NULL) *err = local_err;
	return (id)v;
}

static id
bixi_sync_get_property_if(id self, SEL sel, CFStringRef key, int *err)
{
	int local_err = 0;
	id res = bixi_sync_get_property(self, sel, key, &local_err);
	if (err != NULL) {
		*err = (local_err == -12783) ? 0 : local_err;
	}
	return res;
}

static int
bixi_sync_set_property(id self, __unused SEL sel, CFStringRef key, id val)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL || key == NULL) {
		return 0;
	}
	uint32_t new_sensor = 0u;
	pthread_mutex_lock(&st->lock);
	bixi_sync_trace_prop(st, "setProp", key, 0, val != nil);
	if ((bixi_str_eq(key, bixi_syms.prop_master_config) ||
	     CFEqual(key, CFSTR("MasterConfiguration")) ||
	     CFEqual(key, CFSTR("PrimaryStreamConfiguration"))) &&
	    val != nil && CFGetTypeID((CFTypeRef)val) == CFDictionaryGetTypeID()) {
		if (st->master_config != NULL) CFRelease(st->master_config);
		st->master_config = CFDictionaryCreateCopy(NULL, (CFDictionaryRef)val);
		CFTypeRef mfig = CFDictionaryGetValue((CFDictionaryRef)val, bixi_syms.mk_master);
		if (mfig == NULL) mfig = CFDictionaryGetValue((CFDictionaryRef)val, CFSTR("PrimaryStream"));
		if (mfig == NULL) mfig = CFDictionaryGetValue((CFDictionaryRef)val, CFSTR("PrimaryStreamPortType"));
		if (mfig == NULL) mfig = CFDictionaryGetValue((CFDictionaryRef)val, CFSTR("Master"));
		if (mfig == NULL) mfig = CFDictionaryGetValue((CFDictionaryRef)val, CFSTR("MasterPortType"));
		new_sensor = bixi_sensor_for_fig_stream(st, mfig);
		if (new_sensor == 0u && mfig != NULL && CFGetTypeID(mfig) == CFStringGetTypeID()) {
			if (bixi_str_eq((CFStringRef)mfig, bixi_syms.port_back) ||
			    CFEqual(mfig, CFSTR("PortTypeBack"))) {
				new_sensor = 1u;
			} else if (bixi_str_eq((CFStringRef)mfig, bixi_syms.port_back_superwide) ||
			    CFEqual(mfig, CFSTR("PortTypeBackSuperWide"))) {
				new_sensor = 3u;
			}
		}
	} else if ((bixi_str_eq(key, bixi_syms.prop_active_streams) || CFEqual(key, CFSTR("ActiveStreams"))) &&
	    val != nil && CFGetTypeID((CFTypeRef)val) == CFArrayGetTypeID()) {
		if (st->active_fig_streams != NULL) CFRelease(st->active_fig_streams);
		st->active_fig_streams = CFArrayCreateCopy(NULL, (CFArrayRef)val);
		if (CFArrayGetCount((CFArrayRef)val) == 1) {
			new_sensor = bixi_sensor_for_fig_stream(st, CFArrayGetValueAtIndex((CFArrayRef)val, 0));
		}
	}
	pthread_mutex_unlock(&st->lock);
	if (new_sensor != 0u) {
		bixi_sync_switch_master_sensor(st, new_sensor, "setProperty");
	}
	return 0;
}

static int
bixi_sync_set_active_streams(id self, __unused SEL sel, id streams_arr)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL) {
		return 0;
	}
	uint32_t only_sensor = 0u;
	pthread_mutex_lock(&st->lock);
	if (st->trace_logged < 96u) {
		CFIndex cnt = (streams_arr != nil && CFGetTypeID((CFTypeRef)streams_arr) == CFArrayGetTypeID()) ?
		    CFArrayGetCount((CFArrayRef)streams_arr) : -1;
		st->trace_logged++;
		say("annibale: syncgroup: setActiveStreams(count=%ld) -> 0\n", (long)cnt);
	}
	if (streams_arr != nil && CFGetTypeID((CFTypeRef)streams_arr) == CFArrayGetTypeID()) {
		if (st->active_streams != NULL) CFRelease(st->active_streams);
		st->active_streams = CFArrayCreateCopy(NULL, (CFArrayRef)streams_arr);
		bixi_set_super_ivar_ptr(self, "_activeStreams", (void *)st->active_streams);
		if (st->active_fig_streams != NULL) CFRelease(st->active_fig_streams);
		st->active_fig_streams = bixi_make_fig_stream_array(st->active_streams);
		if (CFArrayGetCount(st->active_streams) == 1) {
			only_sensor = bixi_sensor_for_bw_stream((id)CFArrayGetValueAtIndex(st->active_streams, 0));
		}
	} else {
		if (st->active_streams != NULL) CFRelease(st->active_streams);
		st->active_streams = CFArrayCreate(NULL, NULL, 0, &kCFTypeArrayCallBacks);
		bixi_set_super_ivar_ptr(self, "_activeStreams", (void *)st->active_streams);
		if (st->active_fig_streams != NULL) CFRelease(st->active_fig_streams);
		st->active_fig_streams = CFArrayCreate(NULL, NULL, 0, &kCFTypeArrayCallBacks);
	}
	pthread_mutex_unlock(&st->lock);
	if (only_sensor != 0u) {
		bixi_sync_switch_master_sensor(st, only_sensor, "setActiveStreams");
	}
	return 0;
}

static int
bixi_sync_set_master_stream(id self, SEL sel, id master, __unused id slaves)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL || master == nil) {
		return 0;
	}
	uint32_t s = bixi_sensor_for_bw_stream(master);
	pthread_mutex_lock(&st->lock);
	if (st->trace_logged < 96u) {
		st->trace_logged++;
		say("annibale: syncgroup: %s(sensor=%u) -> 0\n", sel_getName(sel), s);
	}
	pthread_mutex_unlock(&st->lock);
	if (s != 0u) {
		bixi_sync_switch_master_sensor(st, s, sel_getName(sel));
	}
	return 0;
}

static int
bixi_sync_set_controls_master(id self, SEL sel, id master)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st != NULL) {
		uint32_t s = bixi_sensor_for_bw_stream(master);
		pthread_mutex_lock(&st->lock);
		if (st->trace_logged < 96u) {
			st->trace_logged++;
			say("annibale: syncgroup: %s(sensor=%u) -> 0\n", sel_getName(sel), s);
		}
		pthread_mutex_unlock(&st->lock);
		if (s != 0u) {
			bixi_sync_switch_master_sensor(st, s, sel_getName(sel));
		}
	}
	return 0;
}

static bool
bixi_selector_in_list(const char *name, const struct method_spec *list, size_t n)
{
	for (size_t i = 0; i < n; i++) {
		if (strcmp(list[i].selector, name) == 0) {
			return true;
		}
	}
	return false;
}

static char
bixi_type_ret_char(const char *enc)
{
	if (enc == NULL) return '\0';
	while (*enc == 'r' || *enc == 'n' || *enc == 'N' || *enc == 'o' ||
	       *enc == 'O' || *enc == 'R' || *enc == 'V') {
		enc++;
	}
	return *enc;
}

static Class
bixi_sync_ensure_class(void)
{
	if (bixi_sync_group_cls != NULL) {
		return bixi_sync_group_cls;
	}
	Class base = objc_getClass("BWFigCaptureSynchronizedStreamsGroup");
	if (base == NULL) {
		return NULL;
	}
	Class cls = objc_allocateClassPair(base, "AnnibaleSyncStreamsGroup", 0);
	if (cls == NULL) {
		bixi_sync_group_cls = objc_getClass("AnnibaleSyncStreamsGroup");
		if (bixi_sync_group_cls != NULL) {
			Ivar iv = class_getInstanceVariable(bixi_sync_group_cls, "_bixiState");
			if (iv != NULL) bixi_sync_state_offset = ivar_getOffset(iv);
		}
		return bixi_sync_group_cls;
	}
	class_addIvar(cls, "_bixiState", sizeof(void *), (uint8_t)__builtin_ctz((unsigned)sizeof(void *)), "^v");
	static const struct method_spec methods[] = {
		{ "dealloc", "v@:", (IMP)bixi_sync_dealloc },
		{ "streams", "@@:", (IMP)bixi_sync_streams },
		{ "activeStreams", "@@:", (IMP)bixi_sync_active_streams },
		{ "synchronizationMaster", "@@:", (IMP)bixi_sync_master },
		{ "defaultSynchronizationMaster", "@@:", (IMP)bixi_sync_default_master },
		{ "synchronizationPrimaryStream", "@@:", (IMP)bixi_sync_master },
		{ "defaultSynchronizationPrimaryStream", "@@:", (IMP)bixi_sync_default_master },
		{ "setSynchronizationMaster:", "v@:@", (IMP)bixi_sync_set_master_prop },
		{ "setSynchronizationPrimaryStream:", "v@:@", (IMP)bixi_sync_set_master_prop },
		{ "synchronizationMasterIsConfigurable", "B@:", (IMP)bixi_sync_master_configurable },
		{ "stopSupported", "B@:", (IMP)bixi_sync_stop_supported },
		{ "isInvalidated", "B@:", (IMP)bixi_sync_is_invalidated },
		{ "invalidated", "B@:", (IMP)bixi_sync_is_invalidated },
		{ "stop", "i@:", (IMP)bixi_sync_stop },
		{ "invalidate", "v@:", (IMP)bixi_sync_invalidate },
		{ "figCaptureSynchronizedStreamsGroup", "^v@:", (IMP)bixi_sync_fig_obj },
		{ "supportedProperties", "@@:", (IMP)bixi_sync_supported_props },
		{ "baseZoomFactorsByPortType", "@@:", (IMP)bixi_sync_base_zoom_dict },
		{ "clientBaseZoomFactorsByPortType", "@@:", (IMP)bixi_sync_base_zoom_dict },
		{ "cameraViewMatricesByPortType", "@@:", (IMP)bixi_sync_cam_matrices_dict },
		{ "cameraPoseMatricesByPortType", "@@:", (IMP)bixi_sync_cam_matrices_dict },
		{ "copyProperty:error:", "@@:@^i", (IMP)bixi_sync_copy_property },
		{ "copyPropertyIfSupported:error:", "@@:@^i", (IMP)bixi_sync_copy_property_if },
		{ "getProperty:error:", "@@:@^i", (IMP)bixi_sync_get_property },
		{ "getPropertyIfSupported:error:", "@@:@^i", (IMP)bixi_sync_get_property_if },
		{ "setProperty:value:", "i@:@@", (IMP)bixi_sync_set_property },
		{ "setPropertyIfSupported:value:", "i@:@@", (IMP)bixi_sync_set_property },
		{ "setActiveStreams:", "i@:@", (IMP)bixi_sync_set_active_streams },
		{ "setMasterStream:slaveConfigurationByPortType:", "i@:@@", (IMP)bixi_sync_set_master_stream },
		{ "setMasterStream:slaveConfigurationsByPortType:", "i@:@@", (IMP)bixi_sync_set_master_stream },
		{ "setPrimaryStream:secondaryStreamConfigurationByPortType:", "i@:@@", (IMP)bixi_sync_set_master_stream },
		{ "setPrimaryStream:secondaryStreamConfigurationsByPortType:", "i@:@@", (IMP)bixi_sync_set_master_stream },
		{ "setCameraControlsMasterStream:", "i@:@", (IMP)bixi_sync_set_controls_master },
		{ "setCameraControlsPrimaryStream:", "i@:@", (IMP)bixi_sync_set_controls_master },
	};
	size_t n_explicit = sizeof(methods) / sizeof(methods[0]);
	for (size_t i = 0; i < n_explicit; i++) {
		class_addMethod(cls, sel_registerName(methods[i].selector), methods[i].imp, methods[i].types);
	}

	/* Introspect real iOS 26.6.2 superclass layout once & guard unhandled set* methods from NULL _syncGroup */
	unsigned int ni = 0, nm = 0;
	Ivar *ivars = class_copyIvarList(base, &ni);
	if (ivars != NULL) {
		char ibuf[320];
		size_t pos = 0;
		ibuf[0] = '\0';
		for (unsigned int i = 0; i < ni && pos + 32 < sizeof(ibuf); i++) {
			const char *inm = ivar_getName(ivars[i]);
			if (inm != NULL) {
				pos += (size_t)snprintf(ibuf + pos, sizeof(ibuf) - pos, "%s%s", pos ? "," : "", inm);
			}
		}
		say("annibale: syncgroup: super BWFigCaptureSynchronizedStreamsGroup ivars(%u): %s\n", ni, ibuf);
		free(ivars);
	}
	Method *mlist = class_copyMethodList(base, &nm);
	if (mlist != NULL) {
		unsigned auto_wrapped = 0;
		for (unsigned int i = 0; i < nm; i++) {
			SEL msel = method_getName(mlist[i]);
			const char *sname = sel_getName(msel);
			const char *enc = method_getTypeEncoding(mlist[i]);
			if (sname == NULL || enc == NULL) continue;
			bool overridden = bixi_selector_in_list(sname, methods, n_explicit);
			if (!overridden && strncmp(sname, "set", 3) == 0 && strncmp(sname, "setValue:", 9) != 0) {
				char rc = bixi_type_ret_char(enc);
				if (rc == 'i') {
					class_addMethod(cls, msel, (IMP)bixi_sync_unhandled_ret_zero, enc);
					auto_wrapped++;
					overridden = true;
				} else if (rc == 'v') {
					class_addMethod(cls, msel, (IMP)bixi_sync_unhandled_ret_void, enc);
					auto_wrapped++;
					overridden = true;
				}
			}
			if (i < 48u) {
				say("annibale: syncgroup: super method[%u] '%s' enc='%s' %s\n",
				    i, sname, enc, overridden ? "[ours]" : "[super]");
			}
		}
		say("annibale: syncgroup: super methods total=%u auto_wrapped=%u\n", nm, auto_wrapped);
		free(mlist);
	}

	objc_registerClassPair(cls);
	Ivar iv = class_getInstanceVariable(cls, "_bixiState");
	if (iv != NULL) {
		bixi_sync_state_offset = ivar_getOffset(iv);
	}
	bixi_sync_group_cls = cls;
	return cls;
}

static bool
bixi_streams_request_is_dual_wide(id streams_arr)
{
	if (streams_arr == nil || CFGetTypeID((CFTypeRef)streams_arr) != CFArrayGetTypeID()) {
		return false;
	}
	CFIndex n = CFArrayGetCount((CFArrayRef)streams_arr);
	if (n < 2) {
		return false;
	}
	bool has_wide = false, has_ultra = false;
	for (CFIndex i = 0; i < n; i++) {
		id s = (id)CFArrayGetValueAtIndex((CFArrayRef)streams_arr, i);
		uint32_t sens = bixi_sensor_for_bw_stream(s);
		if (sens == 1u) has_wide = true;
		else if (sens == 3u) has_ultra = true;
	}
	return has_wide && has_ultra;
}

static void
bixi_trip_dual_circuit_breaker(int last_err)
{
	if (bixi_dual_circuit_tripped) {
		return;
	}
	bixi_dual_circuit_tripped = true;
	int fd = open(BIXI_DUAL_TRIPPED_FLAG, O_CREAT | O_WRONLY | O_TRUNC, 0644);
	if (fd >= 0) {
		char msg[64];
		int n = snprintf(msg, sizeof(msg), "tripped err=%d\n", last_err);
		if (n > 0) (void)write(fd, msg, (size_t)n);
		close(fd);
	}
	say("annibale: syncgroup: CIRCUIT BREAKER TRIPPED (last_err=%d after %u RW fails) — restarting cameracaptured into safe 1x mode\n",
	    last_err, bixi_vsg_rw_failures);
	/* Clean exit lets launchd respawn cameracaptured in <200ms with stable single-camera 1x active */
	_exit(0);
}

/*
 * -[BWFigVideoCaptureSynchronizedStreamsGroup initWithSynchronizedStreamsGroup:activeStreams:
 *   readOnly:baseZoomFactorOverrides:clientBaseZoomFactorsByPortType:error:]
 * Pure pointer/scalar ABI (100% arm64/arm64e safe).
 * On failure with our AnnibaleSyncStreamsGroup, safely allocs a fresh instance per compat mode
 * (since failed ObjC init releases self) and locks the first mode that succeeds with err==0.
 * If !readOnly still fails across all 6 modes 3 consecutive times, trips the circuit breaker.
 */
static id
bixi_video_sync_group_init(id self, SEL selector, id sync_group, id active_streams, bool read_only,
    id zoom_overrides, id client_base_zooms, int *err_out)
{
	typedef id (*vsg_init_fn)(id, SEL, id, id, bool, id, id, int *);
	static unsigned vsg_ok_logs, vsg_err_logs;
	int local_err = 0;
	int *err_ptr = (err_out != NULL) ? err_out : &local_err;
	Class vsg_cls = object_getClass(self);
	struct bixi_sync_state *st = bixi_sync_get_state(sync_group);
	unsigned start_mode = st != NULL ? st->compat_mode : 0u;
	CFIndex na = (active_streams != nil && CFGetTypeID((CFTypeRef)active_streams) == CFArrayGetTypeID()) ?
	    CFArrayGetCount((CFArrayRef)active_streams) : -1;

	if (st != NULL && !read_only && st->trace_logged > 48u) {
		st->trace_logged = 48u; /* always keep trace headroom for !readOnly bring-up */
	}

	*err_ptr = 0;
	id res = ((vsg_init_fn)original_bixi_video_sync_group_init)(
	    self, selector, sync_group, active_streams, read_only, zoom_overrides, client_base_zooms, err_ptr);

	if ((res == nil || *err_ptr != 0) && st != NULL && !bixi_compat_mode_locked && vsg_cls != NULL) {
		if (vsg_err_logs < 32u) {
			vsg_err_logs++;
			say("annibale: syncgroup: vsg_init m%u failed (ok=%d err=%d active=%ld ro=%d), probing 6 compat modes...\n",
			    start_mode, res != nil ? 1 : 0, *err_ptr, (long)na, read_only ? 1 : 0);
		}
		if (res != nil) {
			CFRelease((CFTypeRef)res);
			res = nil;
		}
		for (unsigned m = 0u; m < BIXI_COMPAT_MODE_COUNT && res == nil; m++) {
			if (m == start_mode) {
				continue;
			}
			pthread_mutex_lock(&st->lock);
			st->compat_mode = m;
			pthread_mutex_unlock(&st->lock);
			*err_ptr = 0;
			id fresh = ((id (*)(Class, SEL))objc_msgSend)(vsg_cls, sel_registerName("alloc"));
			if (fresh == nil) {
				break;
			}
			id cand = ((vsg_init_fn)original_bixi_video_sync_group_init)(
			    fresh, selector, sync_group, active_streams, read_only, zoom_overrides, client_base_zooms, err_ptr);
			if (vsg_err_logs < 48u) {
				vsg_err_logs++;
				say("annibale: syncgroup: vsg_init retry m%u -> ok=%d err=%d (active=%ld ro=%d)\n",
				    m, cand != nil ? 1 : 0, *err_ptr, (long)na, read_only ? 1 : 0);
			}
			if (cand != nil && *err_ptr == 0) {
				res = cand;
				bixi_locked_compat_mode = m;
				bixi_compat_mode_locked = true;
				break;
			}
			if (cand != nil) {
				CFRelease((CFTypeRef)cand);
			}
		}
	} else if (res != nil && *err_ptr == 0 && st != NULL && !read_only) {
		bixi_locked_compat_mode = st->compat_mode;
		bixi_compat_mode_locked = true;
	}

	if (res == nil || *err_ptr != 0) {
		if (vsg_err_logs < 64u) {
			vsg_err_logs++;
			say("annibale: syncgroup: vsg_init FINAL FAIL err=%d active=%ld ro=%d\n",
			    *err_ptr, (long)na, read_only ? 1 : 0);
		}
		if (st != NULL && !read_only) {
			bixi_vsg_rw_failures++;
			if (bixi_vsg_rw_failures >= 3u) {
				bixi_trip_dual_circuit_breaker(*err_ptr);
			}
		}
	} else {
		if (st != NULL && !read_only) {
			bixi_vsg_rw_failures = 0u;
			/* Anchor default hardware master to Back 1x when Dual Wide session comes online */
			bixi_sync_switch_master_sensor(st, 1u, "vsg_init_ok");
		}
		if (vsg_ok_logs < 12u || (!read_only && vsg_ok_logs < 24u)) {
			vsg_ok_logs++;
			say("annibale: syncgroup: vsg_init OK m%u (active=%ld ro=%d)\n",
			    st != NULL ? st->compat_mode : 0u, (long)na, read_only ? 1 : 0);
		}
	}
	return res;
}

static bool
bixi_dual_wide_enabled(void)
{
	if (bixi_dual_circuit_tripped) {
		return false;
	}
	if (access(BIXI_DUAL_DISABLE_FLAG, F_OK) == 0 || access(BIXI_DUAL_TRIPPED_FLAG, F_OK) == 0) {
		return false;
	}
	return true;
}

static void
bixi_ensure_vsg_init_hook(bool install_hook)
{
	static bool checked;
	if (checked) {
		return;
	}
	checked = true;
	Class cls = objc_getClass("BWFigVideoCaptureSynchronizedStreamsGroup");
	if (cls == NULL) {
		say("annibale: syncgroup: BWFigVideoCaptureSynchronizedStreamsGroup class missing\n");
		return;
	}
	unsigned int count = 0;
	Method *mlist = class_copyMethodList(cls, &count);
	for (unsigned int i = 0; i < count; i++) {
		const char *sname = sel_getName(method_getName(mlist[i]));
		const char *enc = method_getTypeEncoding(mlist[i]);
		if (sname == NULL) {
			continue;
		}
		if (strncmp(sname, "initWithSynchronizedStreamsGroup:", 33) == 0) {
			unsigned colons = 0;
			for (const char *p = sname; *p != '\0'; p++) {
				if (*p == ':') colons++;
			}
			say("annibale: syncgroup: discovered vsg selector '%s' (args=%u enc='%s')\n",
			    sname, colons, enc ? enc : "?");
			if (install_hook && colons == 6u && original_bixi_video_sync_group_init == NULL) {
				original_bixi_video_sync_group_init = method_setImplementation(mlist[i], (IMP)bixi_video_sync_group_init);
				say("annibale: syncgroup: dynamically hooked '%s'\n", sname);
			}
		} else if (strncmp(sname, "_get", 4) == 0 || strncmp(sname, "_compute", 8) == 0 ||
		           strncmp(sname, "setMaster", 9) == 0 || strncmp(sname, "setPrimary", 10) == 0) {
			say("annibale: syncgroup: vsg helper '%s' enc='%s'\n", sname, enc ? enc : "?");
		}
	}
	free(mlist);
}

/* -[BWFigCaptureDevice initWithFigCaptureDevice:deviceID:] hook */
static id
bixi_capture_device_init(id self, SEL selector, void *fig_device, id device_id)
{
	id obj = ((id (*)(id, SEL, void *, id))original_bixi_capture_device_init)(self, selector, fig_device, device_id);
	if (obj == nil) {
		return nil;
	}
	bixi_sync_init_syms();
	bool want_dual = bixi_dual_wide_enabled();
	bixi_ensure_vsg_init_hook(want_dual);
	if (!want_dual) {
		static bool logged_ro;
		if (!logged_ro) {
			logged_ro = true;
			bool tripped = (access(BIXI_DUAL_TRIPPED_FLAG, F_OK) == 0);
			say("annibale: media: Back Dual Wide SyncGroup gated off (%s; stable 1x Back Camera active; dlsym=%u/%u)\n",
			    tripped ? "circuit-breaker tripped" : "disabled by flag",
			    bixi_syms.dlsym_hits, bixi_syms.dlsym_hits + bixi_syms.fallback_hits);
		}
		return obj;
	}
	CFArrayRef streams = ((CFArrayRef (*)(id, SEL))objc_msgSend)(obj, sel_registerName("streams"));
	if (streams == NULL) {
		return obj;
	}
	id wide_stream = nil, ultra_stream = nil;
	CFIndex n = CFArrayGetCount(streams);
	for (CFIndex i = 0; i < n; i++) {
		id s = (id)CFArrayGetValueAtIndex(streams, i);
		uint32_t sens = bixi_sensor_for_bw_stream(s);
		if (sens == 1u) {
			wide_stream = s;
		} else if (sens == 3u) {
			ultra_stream = s;
		}
	}
	if (wide_stream == nil || ultra_stream == nil) {
		return obj;
	}
	Class grp_cls = bixi_sync_ensure_class();
	if (grp_cls == NULL || bixi_sync_state_offset < 0) {
		return obj;
	}
	id grp = class_createInstance(grp_cls, 0);
	if (grp == nil) {
		return obj;
	}
	struct bixi_sync_state *st = bixi_sync_state_create(wide_stream, ultra_stream);
	if (st == NULL) {
		CFRelease((CFTypeRef)grp);
		return obj;
	}
	bixi_sync_set_state(grp, st);
	bixi_sync_populate_super_ivars(grp, st);

	const void *one_grp[1] = { grp };
	CFArrayRef arr = CFArrayCreate(NULL, one_grp, 1, &kCFTypeArrayCallBacks);
	bixi_dev_map_store(obj, grp, arr);

	Ivar iv = class_getInstanceVariable(object_getClass(obj), "_synchronizedStreamsGroups");
	if (iv != NULL) {
		CFArrayRef cur = (CFArrayRef)object_getIvar(obj, iv);
		if (cur == NULL || CFArrayGetCount(cur) == 0) {
			/* Transfer one +1 ref of arr to BWFigCaptureDevice's ivar; do NOT CFRelease Apple's empty singleton. */
			object_setIvar(obj, iv, (id)CFRetain(arr));
		}
	}
	CFRelease(arr);
	CFRelease((CFTypeRef)grp);
	{
		char s_mc[48], s_mck[48], s_mk0[48], s_mk1[48];
		bixi_cfstr_cstr(bixi_syms.prop_master_config, s_mc, sizeof(s_mc));
		bixi_cfstr_cstr(bixi_syms.prop_master_config_keys, s_mck, sizeof(s_mck));
		bixi_cfstr_cstr(bixi_syms.mk_master, s_mk0, sizeof(s_mk0));
		bixi_cfstr_cstr(bixi_syms.mk_slaves_by_port, s_mk1, sizeof(s_mk1));
		say("annibale: media: attached AnnibaleSyncStreamsGroup Stage5.9 (m%u dlsym=%u/%u mc='%s' mck='%s' mk='%s','%s')\n",
		    st->compat_mode, bixi_syms.dlsym_hits, bixi_syms.dlsym_hits + bixi_syms.fallback_hits,
		    s_mc, s_mck, s_mk0, s_mk1);
	}
	return obj;
}

/* -[BWFigCaptureDevice synchronizedStreamsGroups] hook */
static id
bixi_device_sync_groups(id self, SEL selector)
{
	CFArrayRef arr = bixi_dev_map_lookup_array(self);
	if (arr != NULL) {
		return (id)arr;
	}
	return ((id (*)(id, SEL))original_bixi_device_sync_groups)(self, selector);
}

/* -[BWFigCaptureDevice copySynchronizedStreamsGroupForStreams:error:] hook (rate-limited log + storm breaker) */
static id
bixi_device_copy_sync_group(id self, SEL selector, id streams_arr, int *err)
{
	static unsigned copy_hits;
	static time_t storm_win_start;
	static unsigned storm_win_hits;
	id grp = bixi_dev_map_lookup_group(self);
	if (grp != nil && bixi_streams_request_is_dual_wide(streams_arr)) {
		if (bixi_dual_circuit_tripped) {
			if (err != NULL) *err = -12783;
			return nil;
		}
		time_t now = time(NULL);
		if (storm_win_start == 0 || now - storm_win_start > 3) {
			storm_win_start = now;
			storm_win_hits = 1u;
		} else {
			storm_win_hits++;
			if (storm_win_hits >= 12u) {
				say("annibale: syncgroup: retry storm detected (%u calls in <=3s, total=%u) — tripping breaker\n",
				    storm_win_hits, copy_hits);
				bixi_trip_dual_circuit_breaker(-12789);
				if (err != NULL) *err = -12783;
				return nil;
			}
		}
		if (err != NULL) *err = 0;
		copy_hits++;
		if (copy_hits <= 8u || (copy_hits % 500u) == 0u) {
			say("annibale: syncgroup: copySynchronizedStreamsGroupForStreams -> AnnibaleSyncStreamsGroup (#%u)\n",
			    copy_hits);
		}
		return (id)CFRetain((CFTypeRef)grp);
	}
	return ((id (*)(id, SEL, id, int *))original_bixi_device_copy_sync_group)(self, selector, streams_arr, err);
}

/* -[BWFigCaptureDevice resetSynchronizedStreamsGroups] hook */
static void
bixi_device_reset_sync_groups(id self, SEL selector)
{
	id grp = bixi_dev_map_lookup_group(self);
	if (grp != nil) {
		struct bixi_sync_state *st = bixi_sync_get_state(grp);
		if (st != NULL) {
			bixi_sync_switch_master_sensor(st, 1u, "resetSynchronizedStreamsGroups");
		}
		return;
	}
	((void (*)(id, SEL))original_bixi_device_reset_sync_groups)(self, selector);
}

static bool
bixi_key_is_supported_sync_groups(CFStringRef key)
{
	if (key == NULL) return false;
	return bixi_str_eq(key, bixi_syms.dev_prop_supported_sync_groups) ||
	    CFEqual(key, CFSTR("SupportedSynchronizedStreamsGroups"));
}

static id
bixi_device_copy_prop(id self, SEL selector, CFStringRef key, int *err)
{
	if (bixi_key_is_supported_sync_groups(key)) {
		static bool logged;
		if (!logged) {
			logged = true;
			say("annibale: syncgroup: observed BWFigCaptureDevice copyProperty:SupportedSynchronizedStreamsGroups\n");
		}
	}
	return ((id (*)(id, SEL, CFStringRef, int *))original_bixi_device_copy_prop)(self, selector, key, err);
}

static id
bixi_device_copy_prop_if(id self, SEL selector, CFStringRef key, int *err)
{
	if (bixi_key_is_supported_sync_groups(key)) {
		static bool logged;
		if (!logged) {
			logged = true;
			say("annibale: syncgroup: observed BWFigCaptureDevice copyPropertyIfSupported:SupportedSynchronizedStreamsGroups\n");
		}
	}
	return ((id (*)(id, SEL, CFStringRef, int *))original_bixi_device_copy_prop_if)(self, selector, key, err);
}

static id
bixi_device_get_prop(id self, SEL selector, CFStringRef key, int *err)
{
	if (bixi_key_is_supported_sync_groups(key)) {
		static bool logged;
		if (!logged) {
			logged = true;
			say("annibale: syncgroup: observed BWFigCaptureDevice getProperty:SupportedSynchronizedStreamsGroups\n");
		}
	}
	return ((id (*)(id, SEL, CFStringRef, int *))original_bixi_device_get_prop)(self, selector, key, err);
}

static id
bixi_device_get_prop_if(id self, SEL selector, CFStringRef key, int *err)
{
	if (bixi_key_is_supported_sync_groups(key)) {
		static bool logged;
		if (!logged) {
			logged = true;
			say("annibale: syncgroup: observed BWFigCaptureDevice getPropertyIfSupported:SupportedSynchronizedStreamsGroups\n");
		}
	}
	return ((id (*)(id, SEL, CFStringRef, int *))original_bixi_device_get_prop_if)(self, selector, key, err);
}
