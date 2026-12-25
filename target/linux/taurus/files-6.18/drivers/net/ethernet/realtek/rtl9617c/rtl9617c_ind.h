#ifndef RTL9617C_IND_H
#define RTL9617C_IND_H

#include <linux/io.h>
#include <linux/mutex.h>
#include <linux/types.h>

#define RTL_NE_IND_FAST_POLLS		64
#define RTL_NE_IND_TIMEOUT_US		5000
#define RTL_NE_IND_SLOW_TIMEOUT_US	50000

enum rtl_ne_ind_chan {
	RTL_NE_IND_L2FE_IPPB,
	RTL_NE_IND_L2FE_ILPB,
	RTL_NE_IND_L2FE_ELPB,
	RTL_NE_IND_L2FE_MMSHP,
	RTL_NE_IND_L2FE_FDB,
	RTL_NE_IND_L2FE_VE_FIB,
	RTL_NE_IND_L2FE_VE_VID,
	RTL_NE_IND_L2FE_DPB,
	RTL_NE_IND_L2FE_ARB_MC_FIB,
	RTL_NE_IND_L2FE_PORT_DBUF,
	RTL_NE_IND_L2FE_PDPID_MAP,
	RTL_NE_IND_L2FE_CLE_KEY,
	RTL_NE_IND_L2FE_CLE_FIB,
	RTL_NE_IND_L2FE_PONCLE_KEY,
	RTL_NE_IND_L2FE_PONCLE_FIB,
	RTL_NE_IND_L2FE_NON_KNOWN_POL,
	RTL_NE_IND_L2FE_SPCL_PKT,
	RTL_NE_IND_L2FE_ETHTYPE_ENC,
	RTL_NE_IND_L2TE_SHP_PORT,
	RTL_NE_IND_L2TE_POL_PORT,
	RTL_NE_IND_L2TE_POL_PKT_TYPE,
	RTL_NE_IND_L2TE_POL_AGR_FLOW,
	RTL_NE_IND_L2TE_PM,
	RTL_NE_IND_L2TE_CB_FREECNT,
	RTL_NE_IND_L3TE_SHP_PORT,
	RTL_NE_IND_L3TE_POL_PORT,
	RTL_NE_IND_L3TE_POL_PKT_TYPE,
	RTL_NE_IND_L3TE_POL_FLOW,
	RTL_NE_IND_L3TE_POL_GRP,
	RTL_NE_IND_L3TE_POL_FLOW3,
	RTL_NE_IND_L3TE_PM,
	RTL_NE_IND_L3TE_WRED_AFGS,
	RTL_NE_IND_L3TE_WRED_PROF,
	RTL_NE_IND_L3TE_WRED_SEL,
	RTL_NE_IND_L3TE_PIE_VOQ,
	RTL_NE_IND_L3TE_CB_FREECNT,
	RTL_NE_IND_L3TE_CB_VOQ_PROF,
	RTL_NE_IND_L3TE_CB_VOQ_SEL,
	RTL_NE_IND_NI_RXMIB,
	RTL_NE_IND_NI_TXMIB,
	RTL_NE_IND_NI_XGE_MIB,
	RTL_NE_IND_QM_AXI_ATTRIB,
	RTL_NE_IND_MCE,
	RTL_NE_IND_L3FE_SPCL_PKT,
	RTL_NE_IND_L3FE_CLS_KEY,
	RTL_NE_IND_L3FE_CLS_FIB,
	RTL_NE_IND_L3FE_INTF,
	RTL_NE_IND_L3FE_DUAL,
	RTL_NE_IND_L3FE_CAM,
	RTL_NE_IND_L3FE_COUNTER,
	RTL_NE_IND_L3FE_RX_COUNTER,
	RTL_NE_IND_L3FE_CACHE,
	RTL_NE_IND_L3FE_MASK,
	RTL_NE_IND_L3FE_AGE,
	RTL_NE_IND_L3FE_SYNC,
	RTL_NE_IND_MAX,
};

struct rtl_ne_ind {
	void __iomem *base;
	struct mutex lock[RTL_NE_IND_MAX];
};

void rtl_ne_ind_init(struct rtl_ne_ind *ind, void __iomem *base);
void rtl_ne_ind_destroy(struct rtl_ne_ind *ind);

static inline void rtl_ne_ind_lock(struct rtl_ne_ind *ind,
				   enum rtl_ne_ind_chan chan)
{
	mutex_lock(&ind->lock[chan]);
}

static inline void rtl_ne_ind_unlock(struct rtl_ne_ind *ind,
				     enum rtl_ne_ind_chan chan)
{
	mutex_unlock(&ind->lock[chan]);
}

int rtl_ne_ind_wait_timeout_locked(struct rtl_ne_ind *ind,
				   enum rtl_ne_ind_chan chan, unsigned int reg,
				   u32 busy, unsigned int timeout_us);
int rtl_ne_ind_wait_locked(struct rtl_ne_ind *ind, enum rtl_ne_ind_chan chan,
			   unsigned int reg, u32 busy);
int rtl_ne_ind_exec_timeout_locked(struct rtl_ne_ind *ind,
				   enum rtl_ne_ind_chan chan, unsigned int reg,
				   u32 cmd, u32 busy, unsigned int timeout_us);
int rtl_ne_ind_exec_locked(struct rtl_ne_ind *ind, enum rtl_ne_ind_chan chan,
			   unsigned int reg, u32 cmd, u32 busy);
int rtl_ne_ind_read_desc_locked(struct rtl_ne_ind *ind,
				enum rtl_ne_ind_chan chan, unsigned int cmd_reg,
				u32 cmd, u32 busy, unsigned int data0_reg,
				u32 *words, unsigned int count);
int rtl_ne_ind_write_desc_locked(struct rtl_ne_ind *ind,
				 enum rtl_ne_ind_chan chan,
				 unsigned int cmd_reg, u32 cmd, u32 busy,
				 unsigned int data0_reg, const u32 *words,
				 unsigned int count);
int rtl_ne_ind_read_asc_locked(struct rtl_ne_ind *ind,
			       enum rtl_ne_ind_chan chan, unsigned int cmd_reg,
			       u32 cmd, u32 busy, unsigned int data_base,
			       u32 *words, unsigned int count);

int rtl_ne_ind_exec_timeout(struct rtl_ne_ind *ind, enum rtl_ne_ind_chan chan,
			    unsigned int reg, u32 cmd, u32 busy,
			    unsigned int timeout_us);
int rtl_ne_ind_exec(struct rtl_ne_ind *ind, enum rtl_ne_ind_chan chan,
		    unsigned int reg, u32 cmd, u32 busy);
int rtl_ne_ind_read_desc(struct rtl_ne_ind *ind, enum rtl_ne_ind_chan chan,
			 unsigned int cmd_reg, u32 cmd, u32 busy,
			 unsigned int data0_reg, u32 *words,
			 unsigned int count);
int rtl_ne_ind_write_desc(struct rtl_ne_ind *ind, enum rtl_ne_ind_chan chan,
			  unsigned int cmd_reg, u32 cmd, u32 busy,
			  unsigned int data0_reg, const u32 *words,
			  unsigned int count);
int rtl_ne_ind_read_asc(struct rtl_ne_ind *ind, enum rtl_ne_ind_chan chan,
			unsigned int cmd_reg, u32 cmd, u32 busy,
			unsigned int data_base, u32 *words,
			unsigned int count);

#endif
