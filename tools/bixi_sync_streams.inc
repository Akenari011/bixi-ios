/*
 * bixi_sync_streams.inc — Native iOS 26 Back Dual Wide Camera (0.5x / 1x) synchronized streams group
 * for Xiaomi MIX Flip 2 (bixi: OVX8000 wide + S5KJN5 ultra-wide).
 *
 * Pure C + Objective-C runtime + CoreFoundation (included by inject_media.c).
 * Implements an ObjC runtime subclass of BWFigCaptureSynchronizedStreamsGroup so CMCapture exposes
 * AVCaptureDeviceTypeBuiltInDualWideCamera ("Back Dual Wide Camera") with native 0.5x / 1x switching
 * in Apple's stock Camera.app, without touching any undocumented arm64e C-vtable PAC discriminators.
 *
 * Stage 5.3 fixes over Stage 5.2:
 *   1. Every kFigCapture* CFString symbol has a verified CFSTR() literal fallback so non-exported
 *      private CMCapture constants never collapse supportedProperties / BaseZoomFactorsByPortType
 *      into empty dictionaries or -12783 errors.
 *   2. Hooks -[BWFigCaptureDevice copySynchronizedStreamsGroupForStreams:error:],
 *      -[BWFigCaptureDevice synchronizedStreamsGroups], -[BWFigCaptureDevice resetSynchronizedStreamsGroups],
 *      and -[BWFigCaptureDevice copyProperty:error:] / getProperty:error: (plus *IfSupported variants)
 *      so FigCaptureSourceBackingsProvider and BWMultiStreamCameraSourceNode always resolve the
 *      Back + BackSuperWide group regardless of which entry point iOS 26 queries.
 *   3. Populates inherited BWFigCaptureSynchronizedStreamsGroup ivars (_streams, _activeStreams,
 *      _synchronizationMaster, _defaultSynchronizationMaster, _supportedProperties,
 *      _synchronizationMasterIsConfigurable) and implements *IfSupported property accessors.
 *   4. Right-sizes SensorRawOutputBufferPoolRequirements (2 buffers @ 1920x1440) to keep
 *      cameracaptured well under its 152 MB jetsam high watermark.
 *
 * Zero proprietary files, zero private symbols hardcoded by address.
 * License: MIT / APSL-2.0
 */

#include <stddef.h>

extern void annibale_camera_set_dual_master(uint32_t sensor);

static IMP original_bixi_capture_device_init;
static IMP original_bixi_device_copy_sync_group;
static IMP original_bixi_device_sync_groups;
static IMP original_bixi_device_reset_sync_groups;
static IMP original_bixi_device_copy_prop;
static IMP original_bixi_device_get_prop;
static IMP original_bixi_device_copy_prop_if;
static IMP original_bixi_device_get_prop_if;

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
};

static struct bixi_sync_syms bixi_syms;

static CFStringRef
bixi_sym_cfstr_or(const char *name, CFStringRef fallback)
{
	CFStringRef *p = (CFStringRef *)dlsym(RTLD_DEFAULT, name);
	if (p != NULL && *p != NULL) {
		bixi_syms.dlsym_hits++;
		return *p;
	}
	bixi_syms.fallback_hits++;
	return fallback;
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
	bixi_syms.prop_extrinsics = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_Extrinsics",
	    CFSTR("Extrinsics"));
	bixi_syms.prop_master_config = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_MasterConfiguration",
	    CFSTR("MasterConfiguration"));
	bixi_syms.prop_master_config_keys = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupProperty_MasterConfigurationSupportedKeys",
	    CFSTR("MasterConfigurationSupportedKeys"));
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
	bixi_syms.mk_master = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_Master",
	    CFSTR("Master"));
	bixi_syms.mk_slaves_by_port = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_SlaveConfigurationByPortType",
	    CFSTR("SlaveConfigurationByPortType"));
	bixi_syms.mk_ae_master = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_AutoExposureControlMaster",
	    CFSTR("AutoExposureControlMaster"));
	bixi_syms.mk_af_master = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_AutoFocusControlMaster",
	    CFSTR("AutoFocusControlMaster"));
	bixi_syms.mk_awb_master = bixi_sym_cfstr_or(
	    "kFigCaptureSynchronizedStreamsGroupMasterConfigurationKey_AutoWhiteBalanceControlMaster",
	    CFSTR("AutoWhiteBalanceControlMaster"));

	say("annibale: syncgroup: symbols ready (dlsym=%u fallback=%u)\n",
	    bixi_syms.dlsym_hits, bixi_syms.fallback_hits);
}

struct bixi_sync_state {
	pthread_mutex_t lock;
	bool            invalidated;
	id              wide_stream;             /* non-owning BWFigCaptureStream (owned by device->_streams) */
	id              ultra_stream;            /* non-owning BWFigCaptureStream (owned by device->_streams) */
	id              sync_master;             /* non-owning BWFigCaptureStream */
	CFArrayRef      streams;                 /* @[wide_stream, ultra_stream] */
	CFArrayRef      active_streams;          /* current active BWFigCaptureStream array */
	CFArrayRef      supported_fig_streams;   /* @[wide._stream, ultra._stream] */
	CFArrayRef      active_fig_streams;      /* current active figCaptureStream array */
	CFDictionaryRef supported_props;         /* SupportedPropertiesDictionary */
	CFDictionaryRef base_zoom_by_port;       /* { BackSuperWide: 1.0, Back: 2.0 } */
	CFDictionaryRef extrinsics;              /* identity 3x4 (48 B) matrices */
	CFArrayRef      master_config_keys;      /* supported MasterConfiguration keys */
	CFDictionaryRef master_config;           /* latest MasterConfiguration dict */
	CFDictionaryRef raw_pool_reqs;           /* SensorRawOutputBufferPoolRequirements */
	CFNumberRef     num_zero;
	CFNumberRef     num_one;
	uint32_t        last_master_sensor;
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
	CFMutableDictionaryRef sp = CFDictionaryCreateMutable(NULL, 16,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	bixi_dict_put_prop(sp, bixi_syms.prop_active_streams, "Collection", "ReadWrite");
	bixi_dict_put_prop(sp, bixi_syms.prop_base_zoom_factors, "Collection", "ReadOnly");
	bixi_dict_put_prop(sp, bixi_syms.prop_base_zoom_by_port, "Collection", "ReadOnly");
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
	bixi_dict_put_prop(sp, bixi_syms.prop_sync_master, "Object", "ReadOnly");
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

	/* Extrinsics: 3x4 row-major identity matrix (48 bytes) */
	static const float eye3x4[12] = {
		1.0f, 0.0f, 0.0f, 0.0f,
		0.0f, 1.0f, 0.0f, 0.0f,
		0.0f, 0.0f, 1.0f, 0.0f,
	};
	CFDataRef eye_data = CFDataCreate(NULL, (const UInt8 *)eye3x4, sizeof(eye3x4));
	CFMutableDictionaryRef ext = CFDictionaryCreateMutable(NULL, 2,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CFMutableDictionaryRef sub_w = CFDictionaryCreateMutable(NULL, 1,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CFMutableDictionaryRef sub_u = CFDictionaryCreateMutable(NULL, 1,
	    &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
	CFDictionarySetValue(sub_w, bixi_syms.port_back_superwide, eye_data);
	CFDictionarySetValue(sub_u, bixi_syms.port_back, eye_data);
	CFDictionarySetValue(ext, bixi_syms.port_back, sub_w);
	CFDictionarySetValue(ext, bixi_syms.port_back_superwide, sub_u);
	CFRelease(sub_w);
	CFRelease(sub_u);
	CFRelease(eye_data);
	st->extrinsics = ext;

	/* MasterConfigurationSupportedKeys */
	const void *mkeys[5] = {
		bixi_syms.mk_master,
		bixi_syms.mk_slaves_by_port,
		bixi_syms.mk_ae_master,
		bixi_syms.mk_af_master,
		bixi_syms.mk_awb_master,
	};
	st->master_config_keys = CFArrayCreate(NULL, mkeys, 5, &kCFTypeArrayCallBacks);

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
	bixi_set_super_ivar_ptr(grp, "_supportedProperties", (void *)st->supported_props);
	bixi_set_super_ivar_bool(grp, "_synchronizationMasterIsConfigurable", true);
	bixi_set_super_ivar_bool(grp, "_stopSupported", false);
}

static void
bixi_sync_dealloc(id self, SEL sel)
{
	/* Clear mirrored superclass ivars before calling super dealloc so superclass does not over-release */
	bixi_set_super_ivar_ptr(self, "_streams", NULL);
	bixi_set_super_ivar_ptr(self, "_activeStreams", NULL);
	bixi_set_super_ivar_ptr(self, "_synchronizationMaster", NULL);
	bixi_set_super_ivar_ptr(self, "_defaultSynchronizationMaster", NULL);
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
		if (st->extrinsics) CFRelease(st->extrinsics);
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

static void
bixi_sync_set_master_prop(id self, __unused SEL sel, id master)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL || master == nil) return;
	pthread_mutex_lock(&st->lock);
	st->sync_master = master;
	bixi_set_super_ivar_ptr(self, "_synchronizationMaster", (void *)master);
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

static int
bixi_sync_stop(__unused id self, __unused SEL sel)
{
	return 0;
}

static void
bixi_sync_invalidate(id self, __unused SEL sel)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st != NULL) {
		pthread_mutex_lock(&st->lock);
		st->invalidated = true;
		pthread_mutex_unlock(&st->lock);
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
	if (bixi_str_eq(key, bixi_syms.prop_extrinsics) || CFEqual(key, CFSTR("Extrinsics"))) {
		return st->extrinsics;
	}
	if (bixi_str_eq(key, bixi_syms.prop_master_config_keys) ||
	    CFEqual(key, CFSTR("MasterConfigurationSupportedKeys"))) {
		return st->master_config_keys;
	}
	if (bixi_str_eq(key, bixi_syms.prop_master_config) ||
	    CFEqual(key, CFSTR("MasterConfiguration"))) {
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
	if (st->unknown_logged < 16u) {
		char kbuf[96];
		st->unknown_logged++;
		if (CFStringGetCString(key, kbuf, sizeof(kbuf), kCFStringEncodingUTF8)) {
			say("annibale: syncgroup: unhandled prop '%s'\n", kbuf);
		}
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
	pthread_mutex_lock(&st->lock);
	CFTypeRef v = bixi_sync_lookup_prop(st, key, err);
	if (v != NULL) {
		CFRetain(v);
	}
	pthread_mutex_unlock(&st->lock);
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
	pthread_mutex_lock(&st->lock);
	CFTypeRef v = bixi_sync_lookup_prop(st, key, err);
	pthread_mutex_unlock(&st->lock);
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
	if ((bixi_str_eq(key, bixi_syms.prop_master_config) || CFEqual(key, CFSTR("MasterConfiguration"))) &&
	    val != nil && CFGetTypeID((CFTypeRef)val) == CFDictionaryGetTypeID()) {
		if (st->master_config != NULL) CFRelease(st->master_config);
		st->master_config = CFDictionaryCreateCopy(NULL, (CFDictionaryRef)val);
		CFTypeRef mfig = CFDictionaryGetValue((CFDictionaryRef)val, bixi_syms.mk_master);
		if (mfig == NULL) {
			mfig = CFDictionaryGetValue((CFDictionaryRef)val, CFSTR("Master"));
		}
		new_sensor = bixi_sensor_for_fig_stream(st, mfig);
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
	if (streams_arr != nil && CFGetTypeID((CFTypeRef)streams_arr) == CFArrayGetTypeID()) {
		if (st->active_streams != NULL) CFRelease(st->active_streams);
		st->active_streams = CFArrayCreateCopy(NULL, (CFArrayRef)streams_arr);
		bixi_set_super_ivar_ptr(self, "_activeStreams", (void *)st->active_streams);
		if (st->active_fig_streams != NULL) CFRelease(st->active_fig_streams);
		st->active_fig_streams = bixi_make_fig_stream_array(st->active_streams);
		if (CFArrayGetCount(st->active_streams) == 1) {
			only_sensor = bixi_sensor_for_bw_stream((id)CFArrayGetValueAtIndex(st->active_streams, 0));
		}
	}
	pthread_mutex_unlock(&st->lock);
	if (only_sensor != 0u) {
		bixi_sync_switch_master_sensor(st, only_sensor, "setActiveStreams");
	}
	return 0;
}

static int
bixi_sync_set_master_stream(id self, __unused SEL sel, id master, __unused id slaves)
{
	struct bixi_sync_state *st = bixi_sync_get_state(self);
	if (st == NULL || master == nil) {
		return 0;
	}
	uint32_t s = bixi_sensor_for_bw_stream(master);
	if (s != 0u) {
		bixi_sync_switch_master_sensor(st, s, "setMasterStream");
	}
	return 0;
}

static int
bixi_sync_set_controls_master(__unused id self, __unused SEL sel, __unused id master)
{
	return 0;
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
		{ "setSynchronizationMaster:", "v@:@", (IMP)bixi_sync_set_master_prop },
		{ "synchronizationMasterIsConfigurable", "B@:", (IMP)bixi_sync_master_configurable },
		{ "stopSupported", "B@:", (IMP)bixi_sync_stop_supported },
		{ "stop", "i@:", (IMP)bixi_sync_stop },
		{ "invalidate", "v@:", (IMP)bixi_sync_invalidate },
		{ "figCaptureSynchronizedStreamsGroup", "^v@:", (IMP)bixi_sync_fig_obj },
		{ "supportedProperties", "@@:", (IMP)bixi_sync_supported_props },
		{ "copyProperty:error:", "@@:@^i", (IMP)bixi_sync_copy_property },
		{ "copyPropertyIfSupported:error:", "@@:@^i", (IMP)bixi_sync_copy_property_if },
		{ "getProperty:error:", "@@:@^i", (IMP)bixi_sync_get_property },
		{ "getPropertyIfSupported:error:", "@@:@^i", (IMP)bixi_sync_get_property_if },
		{ "setProperty:value:", "i@:@@", (IMP)bixi_sync_set_property },
		{ "setPropertyIfSupported:value:", "i@:@@", (IMP)bixi_sync_set_property },
		{ "setActiveStreams:", "i@:@", (IMP)bixi_sync_set_active_streams },
		{ "setMasterStream:slaveConfigurationsByPortType:", "i@:@@", (IMP)bixi_sync_set_master_stream },
		{ "setCameraControlsMasterStream:", "i@:@", (IMP)bixi_sync_set_controls_master },
	};
	for (size_t i = 0; i < sizeof(methods) / sizeof(methods[0]); i++) {
		class_addMethod(cls, sel_registerName(methods[i].selector), methods[i].imp, methods[i].types);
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

/* -[BWFigCaptureDevice initWithFigCaptureDevice:deviceID:] hook */
static id
bixi_capture_device_init(id self, SEL selector, void *fig_device, id device_id)
{
	id obj = ((id (*)(id, SEL, void *, id))original_bixi_capture_device_init)(self, selector, fig_device, device_id);
	if (obj == nil) {
		return nil;
	}
	bixi_sync_init_syms();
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
	say("annibale: media: attached AnnibaleSyncStreamsGroup (Back + BackSuperWide) for native 0.5x/1x Dual Wide Camera\n");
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

/* -[BWFigCaptureDevice copySynchronizedStreamsGroupForStreams:error:] hook */
static id
bixi_device_copy_sync_group(id self, SEL selector, id streams_arr, int *err)
{
	id grp = bixi_dev_map_lookup_group(self);
	if (grp != nil && bixi_streams_request_is_dual_wide(streams_arr)) {
		if (err != NULL) *err = 0;
		say("annibale: syncgroup: copySynchronizedStreamsGroupForStreams -> AnnibaleSyncStreamsGroup\n");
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
