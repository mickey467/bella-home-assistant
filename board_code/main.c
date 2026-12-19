#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "tm4c123_regs.h"

/* ============================================================================
 * CSE322: Home Appliances Control - TM4C123GH6PM Firmware (IAR)
 *
 * Pin Map:
 *   PA2 -> Lamp Relay IN (Active-LOW: 0 = ON, 1 = OFF)
 *   PA3 -> Plug Relay IN (Active-LOW: 0 = ON, 1 = OFF)
 *   PA4 -> Magnetic Door Switch (Input + Pull-Up; other wire to GND)
 *          PA4 == 0 -> Door CLOSED, PA4 == 1 -> Door OPEN
 *   PE3 -> LM35 Temperature Sensor OUT (AIN0, 10 mV/C)
 *   PB0 -> HC-05 TXD (U1Rx, 9600 baud)
 *   PB1 -> HC-05 RXD (U1Tx, 9600 baud)
 * ============================================================================ */

#define PIN_LAMP_MASK       (1U << 2)   /* PA2 */
#define PIN_PLUG_MASK       (1U << 3)   /* PA3 */
#define PIN_DOOR_MASK       (1U << 4)   /* PA4 */

/* Set to 1 if PA4 reads HIGH (1) when door is OPEN (standard NO reed switch to GND) */
#define DOOR_OPEN_WHEN_HIGH 1

#define DEFAULT_TEMP_LIMIT  30          /* Default 30 C until LIMIT:<N> received */

/* Global State */
static uint32_t g_msTicks = 0;

static bool g_lampOn = false;
static bool g_plugOn = false;
static bool g_doorOpen = false;
static bool g_alarmActive = false;
static int32_t g_tempLimit = DEFAULT_TEMP_LIMIT;
static float g_lastTempC = 0.0f;

/* ----------------------------------------------------------------------------
 * SysTick Timer: 1 ms period at 16 MHz PIOSC (polled COUNT flag, vector-free)
 * ---------------------------------------------------------------------------- */
static void SysTick_Init(void) {
    NVIC_ST_CTRL_R = 0;
    NVIC_ST_RELOAD_R = 16000U - 1U;     /* 1 ms at 16 MHz PIOSC */
    NVIC_ST_CURRENT_R = 0;
    NVIC_ST_CTRL_R = 0x05U;             /* ENABLE | CLK_SRC (no IRQ vector needed) */
}

static void SysTick_Poll1ms(void) {
    if ((NVIC_ST_CTRL_R & (1U << 16)) != 0U) {
        g_msTicks++;
    }
}

/* ----------------------------------------------------------------------------
 * GPIO Initialization (PA2, PA3 outputs active-LOW; PA4 input with pull-up)
 * ---------------------------------------------------------------------------- */
static void GPIO_PortA_Init(void) {
    SYSCTL_RCGCGPIO_R |= (1U << 0);     /* Enable Port A clock */
    while ((SYSCTL_PRGPIO_R & (1U << 0)) == 0U) {}

    /* Pre-load PA2 and PA3 HIGH (relays OFF for active-LOW) before setting DIR */
    GPIO_PORTA_DATA_R |= (PIN_LAMP_MASK | PIN_PLUG_MASK);

    GPIO_PORTA_AMSEL_R &= ~(PIN_LAMP_MASK | PIN_PLUG_MASK | PIN_DOOR_MASK);
    GPIO_PORTA_AFSEL_R &= ~(PIN_LAMP_MASK | PIN_PLUG_MASK | PIN_DOOR_MASK);
    GPIO_PORTA_PCTL_R  &= ~0x000FFF00U; /* Clear PCTL for PA2, PA3, PA4 */

    GPIO_PORTA_DIR_R   |= (PIN_LAMP_MASK | PIN_PLUG_MASK);  /* PA2, PA3 outputs */
    GPIO_PORTA_DIR_R   &= ~PIN_DOOR_MASK;                   /* PA4 input */
    GPIO_PORTA_PUR_R   |= PIN_DOOR_MASK;                    /* Internal pull-up on PA4 */
    GPIO_PORTA_DEN_R   |= (PIN_LAMP_MASK | PIN_PLUG_MASK | PIN_DOOR_MASK);
}

static bool Read_RawDoorOpen(void) {
    bool pinHigh = ((GPIO_PORTA_DATA_R & PIN_DOOR_MASK) != 0U);
    return DOOR_OPEN_WHEN_HIGH ? pinHigh : !pinHigh;
}

/* ----------------------------------------------------------------------------
 * Active-LOW Relay Helpers
 * ---------------------------------------------------------------------------- */
static void Set_Lamp(bool on) {
    g_lampOn = on;
    if (on) {
        GPIO_PORTA_DATA_R &= ~PIN_LAMP_MASK;    /* Active-LOW -> ON */
    } else {
        GPIO_PORTA_DATA_R |= PIN_LAMP_MASK;     /* HIGH -> OFF */
    }
}

static void Set_Plug(bool on) {
    g_plugOn = on;
    if (on) {
        GPIO_PORTA_DATA_R &= ~PIN_PLUG_MASK;    /* Active-LOW -> ON */
    } else {
        GPIO_PORTA_DATA_R |= PIN_PLUG_MASK;     /* HIGH -> OFF */
    }
}

/* ----------------------------------------------------------------------------
 * UART1 Initialization & Helpers (PB0 = U1Rx, PB1 = U1Tx, 9600 baud @ 16 MHz)
 * Uses 16-byte hardware FIFO so no custom IAR startup vector table is needed.
 * ---------------------------------------------------------------------------- */
static void UART1_Init(void) {
    SYSCTL_RCGCUART_R |= (1U << 1);     /* Enable UART1 clock */
    SYSCTL_RCGCGPIO_R |= (1U << 1);     /* Enable Port B clock */
    while ((SYSCTL_PRUART_R & (1U << 1)) == 0U) {}
    while ((SYSCTL_PRGPIO_R & (1U << 1)) == 0U) {}

    UART1_CTL_R &= ~UART_CTL_UARTEN;    /* Disable UART1 during config */

    /* Baud = 9600 at 16 MHz: 16,000,000 / (16 * 9600) = 104.16667 */
    UART1_IBRD_R = 104U;
    UART1_FBRD_R = 11U;                 /* round(0.16667 * 64) = 11 */
    UART1_LCRH_R = (UART_LCRH_WLEN_8 | UART_LCRH_FEN); /* 8N1 + 16-byte FIFO */
    UART1_CC_R   = 0x05U;               /* Clock source = PIOSC (16 MHz) */

    /* Configure PB0 (U1Rx) and PB1 (U1Tx) */
    GPIO_PORTB_AMSEL_R &= ~0x03U;
    GPIO_PORTB_AFSEL_R |=  0x03U;
    GPIO_PORTB_PCTL_R   = (GPIO_PORTB_PCTL_R & ~0x000000FFU) | 0x00000011U;
    GPIO_PORTB_DEN_R   |=  0x03U;

    UART1_CTL_R |= (UART_CTL_UARTEN | UART_CTL_TXE | UART_CTL_RXE);
}

static void UART1_WriteChar(char c) {
    while ((UART1_FR_R & UART_FR_TXFF) != 0U) {
        SysTick_Poll1ms();
    }
    UART1_DR_R = (uint32_t)c;
}

static void UART1_SendString(const char *str) {
    while (*str != '\0') {
        UART1_WriteChar(*str++);
    }
}

/* ----------------------------------------------------------------------------
 * ADC0 Initialization & Temperature Read (PE3 = AIN0, LM35: 10 mV / C)
 * ---------------------------------------------------------------------------- */
static void ADC0_Init(void) {
    SYSCTL_RCGCADC_R  |= (1U << 0);     /* Enable ADC0 clock */
    SYSCTL_RCGCGPIO_R |= (1U << 4);     /* Enable Port E clock */
    while ((SYSCTL_PRADC_R  & (1U << 0)) == 0U) {}
    while ((SYSCTL_PRGPIO_R & (1U << 4)) == 0U) {}

    GPIO_PORTE_DIR_R   &= ~(1U << 3);   /* PE3 input */
    GPIO_PORTE_AFSEL_R |=  (1U << 3);   /* Alternate function on PE3 */
    GPIO_PORTE_DEN_R   &= ~(1U << 3);   /* Disable digital on PE3 */
    GPIO_PORTE_AMSEL_R |=  (1U << 3);   /* Enable analog on PE3 */

    ADC0_PC_R     = 0x01U;              /* 125 ksps */
    ADC0_ACTSS_R &= ~(1U << 3);         /* Disable SS3 during config */
    ADC0_EMUX_R  &= ~0xF000U;           /* Software trigger for SS3 */
    ADC0_SSMUX3_R = 0U;                 /* Channel AIN0 (PE3) */
    ADC0_SSCTL3_R = 0x06U;              /* IE0 | END0 */
    ADC0_ACTSS_R |= (1U << 3);          /* Enable SS3 */
}

static uint16_t ADC0_ReadSample(void) {
    ADC0_PSSI_R = (1U << 3);            /* Start SS3 conversion */
    while ((ADC0_RIS_R & (1U << 3)) == 0U) {}
    uint16_t val = (uint16_t)(ADC0_SSFIFO3_R & 0xFFFU);
    ADC0_ISC_R = (1U << 3);             /* Clear completion flag */
    return val;
}

static float Read_TemperatureC(void) {
    uint32_t sum = 0;
    const uint32_t samples = 16U;
    for (uint32_t i = 0; i < samples; i++) {
        sum += ADC0_ReadSample();
    }
    float avgAdc = (float)sum / (float)samples;
    /* Vref = 3.3V, 12-bit (4096), LM35 = 10 mV/C -> (avgAdc * 3.3 / 4096) * 100 */
    return (avgAdc * 330.0f) / 4096.0f;
}

/* ----------------------------------------------------------------------------
 * Protocol Helpers
 * ---------------------------------------------------------------------------- */
static void Send_TempLine(float tempC) {
    char msg[32];
    int32_t whole = (int32_t)tempC;
    int32_t tenths = (int32_t)((tempC - (float)whole) * 10.0f + 0.5f);
    if (tenths >= 10) {
        whole += 1;
        tenths = 0;
    }
    if (tenths < 0) {
        tenths = 0;
    }
    snprintf(msg, sizeof(msg), "TEMP:%ld.%ld\n", (long)whole, (long)tenths);
    UART1_SendString(msg);
}

static void Send_FullStatus(void) {
    char msg[32];
    snprintf(msg, sizeof(msg), "LAMP:%d\n", g_lampOn ? 1 : 0);
    UART1_SendString(msg);

    snprintf(msg, sizeof(msg), "PLUG:%d\n", g_plugOn ? 1 : 0);
    UART1_SendString(msg);

    UART1_SendString(g_doorOpen ? "DOOR:OPEN\n" : "DOOR:CLOSED\n");
    Send_TempLine(g_lastTempC);

    snprintf(msg, sizeof(msg), "ALARM:%d\n", g_alarmActive ? 1 : 0);
    UART1_SendString(msg);
}

static void Evaluate_Alarm(bool forceSend) {
    bool overLimit = (g_lastTempC > (float)g_tempLimit);
    if (overLimit != g_alarmActive || forceSend) {
        g_alarmActive = overLimit;
        UART1_SendString(g_alarmActive ? "ALARM:1\n" : "ALARM:0\n");
    }
}

static void Process_Command(const char *cmd) {
    char ack[48];

    if (strcmp(cmd, "LAMP:1") == 0) {
        Set_Lamp(true);
        UART1_SendString("ACK:LAMP:1\n");
    } else if (strcmp(cmd, "LAMP:0") == 0) {
        Set_Lamp(false);
        UART1_SendString("ACK:LAMP:0\n");
    } else if (strcmp(cmd, "PLUG:1") == 0) {
        Set_Plug(true);
        UART1_SendString("ACK:PLUG:1\n");
    } else if (strcmp(cmd, "PLUG:0") == 0) {
        Set_Plug(false);
        UART1_SendString("ACK:PLUG:0\n");
    } else if (strncmp(cmd, "LIMIT:", 6) == 0) {
        int32_t newLimit = atoi(cmd + 6);
        g_tempLimit = newLimit;
        snprintf(ack, sizeof(ack), "ACK:LIMIT:%ld\n", (long)g_tempLimit);
        UART1_SendString(ack);
        Evaluate_Alarm(false);
    } else if (strcmp(cmd, "STATUS?") == 0) {
        Send_FullStatus();
    }
}

static void Poll_UART_Lines(void) {
    static char lineBuf[64];
    static uint32_t lineIdx = 0;

    while ((UART1_FR_R & UART_FR_RXFE) == 0U) {
        char c = (char)(UART1_DR_R & 0xFFU);

        if (c == '\r') {
            continue;
        } else if (c == '\n') {
            if (lineIdx > 0U) {
                lineBuf[lineIdx] = '\0';
                Process_Command(lineBuf);
                lineIdx = 0U;
            }
        } else {
            if (lineIdx < (sizeof(lineBuf) - 1U)) {
                lineBuf[lineIdx++] = c;
            } else {
                lineIdx = 0U; /* Overflow protection */
            }
        }
    }
}

/* ----------------------------------------------------------------------------
 * Main Application Loop
 * ---------------------------------------------------------------------------- */
int main(void) {
    GPIO_PortA_Init();
    UART1_Init();
    ADC0_Init();
    SysTick_Init();

    /* Initial readings at boot */
    g_doorOpen = Read_RawDoorOpen();
    g_lastTempC = Read_TemperatureC();
    g_alarmActive = (g_lastTempC > (float)g_tempLimit);

    bool rawDoorPrev = g_doorOpen;
    uint32_t lastDoorChangeMs = g_msTicks;
    uint32_t lastTempTickMs = g_msTicks;

    while (1) {
        /* 1. Advance 1 ms tick counter if SysTick wrapped */
        SysTick_Poll1ms();

        /* 2. Process incoming Bluetooth commands from UART1 FIFO */
        Poll_UART_Lines();

        /* 3. Debounced magnetic door switch check (30 ms debounce) */
        bool rawDoorNow = Read_RawDoorOpen();
        if (rawDoorNow != rawDoorPrev) {
            rawDoorPrev = rawDoorNow;
            lastDoorChangeMs = g_msTicks;
        } else if ((rawDoorNow != g_doorOpen) && ((g_msTicks - lastDoorChangeMs) >= 30U)) {
            g_doorOpen = rawDoorNow;
            UART1_SendString(g_doorOpen ? "DOOR:OPEN\n" : "DOOR:CLOSED\n");
        }

        /* 4. Periodic 1-second temperature update & alarm check */
        if ((g_msTicks - lastTempTickMs) >= 1000U) {
            lastTempTickMs += 1000U;
            g_lastTempC = Read_TemperatureC();
            Send_TempLine(g_lastTempC);
            Evaluate_Alarm(false);
        }
    }
}
