use std::time::Instant;

const RECOVERED_PERCENT: u8 = 21;

/// Live telemetry is intentionally separate from the legacy panel cache and
/// power policy. None means no valid hardware observation on this UART session.
#[derive(Default)]
pub(crate) struct BatteryTelemetry {
    level: Option<(u8, Instant)>,
    external_power: Option<bool>,
    mcu_low: bool,
}

impl BatteryTelemetry {
    pub(crate) fn report_percent(&mut self, measured: i32, now: Instant) {
        let Ok(percent @ 0..=100) = u8::try_from(measured) else {
            return;
        };
        self.level = Some((percent, now));
        if percent >= RECOVERED_PERCENT {
            self.mcu_low = false;
        }
    }

    pub(crate) fn report_external_power(&mut self, present: bool) {
        self.external_power = Some(present);
        if present {
            self.mcu_low = false;
        }
    }

    pub(crate) fn report_mcu_low(&mut self) {
        if self.external_power != Some(true) {
            self.mcu_low = true;
        }
    }

    pub(crate) fn serial_lost(&mut self) {
        *self = Self::default();
    }

    pub(crate) fn json(&self, now: Instant) -> String {
        let (percent, sample_age_s) = self.level.map_or_else(
            || ("null".into(), "null".into()),
            |(percent, at)| {
                (
                    percent.to_string(),
                    now.saturating_duration_since(at).as_secs().to_string(),
                )
            },
        );
        let external_power = match self.external_power {
            Some(true) => "true",
            Some(false) => "false",
            None => "null",
        };
        format!(
            r#"{{"percent":{percent},"external_power":{external_power},"sample_age_s":{sample_age_s},"mcu_low":{}}}"#,
            self.mcu_low
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    const UNKNOWN: &str =
        r#"{"percent":null,"external_power":null,"sample_age_s":null,"mcu_low":false}"#;

    #[test]
    fn only_a_real_sample_sets_a_level_and_charger_is_independent() {
        let now = Instant::now();
        let mut battery = BatteryTelemetry::default();
        assert_eq!(battery.json(now), UNKNOWN);
        battery.report_percent(101, now);
        battery.report_percent(-1, now);
        assert_eq!(battery.json(now), UNKNOWN);
        battery.report_percent(100, now);
        assert_eq!(
            battery.json(now + Duration::from_secs(99)),
            r#"{"percent":100,"external_power":null,"sample_age_s":99,"mcu_low":false}"#
        );
        battery.report_external_power(false);
        battery.report_percent(0, now + Duration::from_secs(99));
        assert_eq!(
            battery.json(now + Duration::from_secs(99)),
            r#"{"percent":0,"external_power":false,"sample_age_s":0,"mcu_low":false}"#
        );
        battery.serial_lost();
        assert_eq!(battery.json(now + Duration::from_secs(100)), UNKNOWN);
    }

    #[test]
    fn hardware_warning_survives_multiple_polls_and_recovers_through_middle_band() {
        let now = Instant::now();
        let mut battery = BatteryTelemetry::default();
        battery.report_external_power(false);
        battery.report_mcu_low();
        assert_eq!(
            battery.json(now),
            r#"{"percent":null,"external_power":false,"sample_age_s":null,"mcu_low":true}"#
        );
        for percent in [15, 18, 20] {
            battery.report_percent(percent, now);
            assert!(battery.mcu_low);
        }
        battery.report_percent(21, now);
        assert!(!battery.mcu_low);
    }

    #[test]
    fn a_charger_cancels_the_alert_but_does_not_invent_or_refresh_level() {
        let now = Instant::now();
        let mut battery = BatteryTelemetry::default();
        battery.report_mcu_low();
        battery.report_external_power(true);
        battery.report_mcu_low();
        assert_eq!(
            battery.json(now),
            r#"{"percent":null,"external_power":true,"sample_age_s":null,"mcu_low":false}"#
        );
        battery.report_percent(30, now);
        battery.report_external_power(false);
        assert_eq!(
            battery.json(now + Duration::from_secs(10)),
            r#"{"percent":30,"external_power":false,"sample_age_s":10,"mcu_low":false}"#
        );
    }
}
