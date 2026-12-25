#include <linux/iopoll.h>
#include <linux/lockdep.h>
#include <linux/processor.h>
#include <linux/sched.h>

#include "rtl9617c_ind.h"

static struct lock_class_key rtl_ne_ind_keys[RTL_NE_IND_MAX];

static const char * const rtl_ne_ind_names[RTL_NE_IND_MAX] = {
	[RTL_NE_IND_L2FE_IPPB] = "ne_ind_l2fe_ippb",
	[RTL_NE_IND_L2FE_ILPB] = "ne_ind_l2fe_ilpb",
	[RTL_NE_IND_L2FE_ELPB] = "ne_ind_l2fe_elpb",
	[RTL_NE_IND_L2FE_MMSHP] = "ne_ind_l2fe_mmshp",
	[RTL_NE_IND_L2FE_FDB] = "ne_ind_l2fe_fdb",
	[RTL_NE_IND_L2FE_VE_FIB] = "ne_ind_l2fe_ve_fib",
	[RTL_NE_IND_L2FE_VE_VID] = "ne_ind_l2fe_ve_vid",
	[RTL_NE_IND_L2FE_DPB] = "ne_ind_l2fe_dpb",
	[RTL_NE_IND_L2FE_ARB_MC_FIB] = "ne_ind_l2fe_arb_mc_fib",
	[RTL_NE_IND_L2FE_PORT_DBUF] = "ne_ind_l2fe_port_dbuf",
	[RTL_NE_IND_L2FE_PDPID_MAP] = "ne_ind_l2fe_pdpid_map",
	[RTL_NE_IND_L2FE_CLE_KEY] = "ne_ind_l2fe_cle_key",
	[RTL_NE_IND_L2FE_CLE_FIB] = "ne_ind_l2fe_cle_fib",
	[RTL_NE_IND_L2FE_PONCLE_KEY] = "ne_ind_l2fe_poncle_key",
	[RTL_NE_IND_L2FE_PONCLE_FIB] = "ne_ind_l2fe_poncle_fib",
	[RTL_NE_IND_L2FE_NON_KNOWN_POL] = "ne_ind_l2fe_non_known_pol",
	[RTL_NE_IND_L2FE_SPCL_PKT] = "ne_ind_l2fe_spcl_pkt",
	[RTL_NE_IND_L2FE_ETHTYPE_ENC] = "ne_ind_l2fe_ethtype_enc",
	[RTL_NE_IND_L2TE_SHP_PORT] = "ne_ind_l2te_shp_port",
	[RTL_NE_IND_L2TE_POL_PORT] = "ne_ind_l2te_pol_port",
	[RTL_NE_IND_L2TE_POL_PKT_TYPE] = "ne_ind_l2te_pol_pkt_type",
	[RTL_NE_IND_L2TE_POL_AGR_FLOW] = "ne_ind_l2te_pol_agr_flow",
	[RTL_NE_IND_L2TE_PM] = "ne_ind_l2te_pm",
	[RTL_NE_IND_L2TE_CB_FREECNT] = "ne_ind_l2te_cb_freecnt",
	[RTL_NE_IND_L3TE_SHP_PORT] = "ne_ind_l3te_shp_port",
	[RTL_NE_IND_L3TE_POL_PORT] = "ne_ind_l3te_pol_port",
	[RTL_NE_IND_L3TE_POL_PKT_TYPE] = "ne_ind_l3te_pol_pkt_type",
	[RTL_NE_IND_L3TE_POL_FLOW] = "ne_ind_l3te_pol_flow",
	[RTL_NE_IND_L3TE_POL_GRP] = "ne_ind_l3te_pol_grp",
	[RTL_NE_IND_L3TE_POL_FLOW3] = "ne_ind_l3te_pol_flow3",
	[RTL_NE_IND_L3TE_PM] = "ne_ind_l3te_pm",
	[RTL_NE_IND_L3TE_WRED_AFGS] = "ne_ind_l3te_wred_afgs",
	[RTL_NE_IND_L3TE_WRED_PROF] = "ne_ind_l3te_wred_prof",
	[RTL_NE_IND_L3TE_WRED_SEL] = "ne_ind_l3te_wred_sel",
	[RTL_NE_IND_L3TE_PIE_VOQ] = "ne_ind_l3te_pie_voq",
	[RTL_NE_IND_L3TE_CB_FREECNT] = "ne_ind_l3te_cb_freecnt",
	[RTL_NE_IND_L3TE_CB_VOQ_PROF] = "ne_ind_l3te_cb_voq_prof",
	[RTL_NE_IND_L3TE_CB_VOQ_SEL] = "ne_ind_l3te_cb_voq_sel",
	[RTL_NE_IND_NI_RXMIB] = "ne_ind_ni_rxmib",
	[RTL_NE_IND_NI_TXMIB] = "ne_ind_ni_txmib",
	[RTL_NE_IND_NI_XGE_MIB] = "ne_ind_ni_xge_mib",
	[RTL_NE_IND_QM_AXI_ATTRIB] = "ne_ind_qm_axi_attrib",
	[RTL_NE_IND_MCE] = "ne_ind_mce",
	[RTL_NE_IND_L3FE_SPCL_PKT] = "ne_ind_l3fe_spcl_pkt",
	[RTL_NE_IND_L3FE_CLS_KEY] = "ne_ind_l3fe_cls_key",
	[RTL_NE_IND_L3FE_CLS_FIB] = "ne_ind_l3fe_cls_fib",
	[RTL_NE_IND_L3FE_INTF] = "ne_ind_l3fe_intf",
	[RTL_NE_IND_L3FE_DUAL] = "ne_ind_l3fe_dual",
	[RTL_NE_IND_L3FE_CAM] = "ne_ind_l3fe_cam",
	[RTL_NE_IND_L3FE_COUNTER] = "ne_ind_l3fe_counter",
	[RTL_NE_IND_L3FE_RX_COUNTER] = "ne_ind_l3fe_rx_counter",
	[RTL_NE_IND_L3FE_CACHE] = "ne_ind_l3fe_cache",
	[RTL_NE_IND_L3FE_MASK] = "ne_ind_l3fe_mask",
	[RTL_NE_IND_L3FE_AGE] = "ne_ind_l3fe_age",
	[RTL_NE_IND_L3FE_SYNC] = "ne_ind_l3fe_sync",
};

void rtl_ne_ind_init(struct rtl_ne_ind *ind, void __iomem *base)
{
	unsigned int i;

	ind->base = base;
	for (i = 0; i < RTL_NE_IND_MAX; i++) {
		mutex_init(&ind->lock[i]);
		lockdep_set_class_and_name(&ind->lock[i], &rtl_ne_ind_keys[i],
					   rtl_ne_ind_names[i]);
	}
}

void rtl_ne_ind_destroy(struct rtl_ne_ind *ind)
{
	unsigned int i;

	for (i = 0; i < RTL_NE_IND_MAX; i++)
		mutex_destroy(&ind->lock[i]);
}

int rtl_ne_ind_wait_timeout_locked(struct rtl_ne_ind *ind,
				   enum rtl_ne_ind_chan chan, unsigned int reg,
				   u32 busy, unsigned int timeout_us)
{
	void __iomem *addr = ind->base + reg;
	u32 status;
	unsigned int i;

	lockdep_assert_held(&ind->lock[chan]);
	might_sleep();
	for (i = 0; i < RTL_NE_IND_FAST_POLLS; i++) {
		status = readl(addr);
		if (!(status & busy))
			return 0;
		cpu_relax();
	}
	return readl_poll_timeout(addr, status, !(status & busy), 10,
				  timeout_us);
}

int rtl_ne_ind_wait_locked(struct rtl_ne_ind *ind, enum rtl_ne_ind_chan chan,
			   unsigned int reg, u32 busy)
{
	return rtl_ne_ind_wait_timeout_locked(ind, chan, reg, busy,
					      RTL_NE_IND_TIMEOUT_US);
}

int rtl_ne_ind_exec_timeout_locked(struct rtl_ne_ind *ind,
				   enum rtl_ne_ind_chan chan, unsigned int reg,
				   u32 cmd, u32 busy, unsigned int timeout_us)
{
	int ret;

	ret = rtl_ne_ind_wait_timeout_locked(ind, chan, reg, busy, timeout_us);
	if (ret)
		return ret;
	writel(cmd, ind->base + reg);
	return rtl_ne_ind_wait_timeout_locked(ind, chan, reg, busy, timeout_us);
}

int rtl_ne_ind_exec_locked(struct rtl_ne_ind *ind, enum rtl_ne_ind_chan chan,
			   unsigned int reg, u32 cmd, u32 busy)
{
	return rtl_ne_ind_exec_timeout_locked(ind, chan, reg, cmd, busy,
					      RTL_NE_IND_TIMEOUT_US);
}

int rtl_ne_ind_read_desc_locked(struct rtl_ne_ind *ind,
				enum rtl_ne_ind_chan chan, unsigned int cmd_reg,
				u32 cmd, u32 busy, unsigned int data0_reg,
				u32 *words, unsigned int count)
{
	unsigned int i;
	int ret;

	ret = rtl_ne_ind_exec_locked(ind, chan, cmd_reg, cmd, busy);
	if (ret)
		return ret;
	for (i = 0; i < count; i++)
		words[i] = readl(ind->base + data0_reg - i * 4);
	return 0;
}

int rtl_ne_ind_write_desc_locked(struct rtl_ne_ind *ind,
				 enum rtl_ne_ind_chan chan,
				 unsigned int cmd_reg, u32 cmd, u32 busy,
				 unsigned int data0_reg, const u32 *words,
				 unsigned int count)
{
	unsigned int i;
	int ret;

	ret = rtl_ne_ind_wait_locked(ind, chan, cmd_reg, busy);
	if (ret)
		return ret;
	for (i = 0; i < count; i++)
		writel(words[i], ind->base + data0_reg - i * 4);
	writel(cmd, ind->base + cmd_reg);
	return rtl_ne_ind_wait_locked(ind, chan, cmd_reg, busy);
}

int rtl_ne_ind_read_asc_locked(struct rtl_ne_ind *ind,
			       enum rtl_ne_ind_chan chan, unsigned int cmd_reg,
			       u32 cmd, u32 busy, unsigned int data_base,
			       u32 *words, unsigned int count)
{
	unsigned int i;
	int ret;

	ret = rtl_ne_ind_exec_locked(ind, chan, cmd_reg, cmd, busy);
	if (ret)
		return ret;
	for (i = 0; i < count; i++)
		words[i] = readl(ind->base + data_base + i * 4);
	return 0;
}

int rtl_ne_ind_exec_timeout(struct rtl_ne_ind *ind, enum rtl_ne_ind_chan chan,
			    unsigned int reg, u32 cmd, u32 busy,
			    unsigned int timeout_us)
{
	int ret;

	rtl_ne_ind_lock(ind, chan);
	ret = rtl_ne_ind_exec_timeout_locked(ind, chan, reg, cmd, busy,
					     timeout_us);
	rtl_ne_ind_unlock(ind, chan);
	return ret;
}

int rtl_ne_ind_exec(struct rtl_ne_ind *ind, enum rtl_ne_ind_chan chan,
		    unsigned int reg, u32 cmd, u32 busy)
{
	int ret;

	rtl_ne_ind_lock(ind, chan);
	ret = rtl_ne_ind_exec_locked(ind, chan, reg, cmd, busy);
	rtl_ne_ind_unlock(ind, chan);
	return ret;
}

int rtl_ne_ind_read_desc(struct rtl_ne_ind *ind, enum rtl_ne_ind_chan chan,
			 unsigned int cmd_reg, u32 cmd, u32 busy,
			 unsigned int data0_reg, u32 *words,
			 unsigned int count)
{
	int ret;

	rtl_ne_ind_lock(ind, chan);
	ret = rtl_ne_ind_read_desc_locked(ind, chan, cmd_reg, cmd, busy,
					  data0_reg, words, count);
	rtl_ne_ind_unlock(ind, chan);
	return ret;
}

int rtl_ne_ind_write_desc(struct rtl_ne_ind *ind, enum rtl_ne_ind_chan chan,
			  unsigned int cmd_reg, u32 cmd, u32 busy,
			  unsigned int data0_reg, const u32 *words,
			  unsigned int count)
{
	int ret;

	rtl_ne_ind_lock(ind, chan);
	ret = rtl_ne_ind_write_desc_locked(ind, chan, cmd_reg, cmd, busy,
					   data0_reg, words, count);
	rtl_ne_ind_unlock(ind, chan);
	return ret;
}

int rtl_ne_ind_read_asc(struct rtl_ne_ind *ind, enum rtl_ne_ind_chan chan,
			unsigned int cmd_reg, u32 cmd, u32 busy,
			unsigned int data_base, u32 *words,
			unsigned int count)
{
	int ret;

	rtl_ne_ind_lock(ind, chan);
	ret = rtl_ne_ind_read_asc_locked(ind, chan, cmd_reg, cmd, busy,
					 data_base, words, count);
	rtl_ne_ind_unlock(ind, chan);
	return ret;
}
