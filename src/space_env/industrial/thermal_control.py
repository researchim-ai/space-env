"""Current native thermal observations and conservative recovery admission."""

from pydantic import Field

from space_env.runtime.schema import StrictModel


class ThermalControlSpec(StrictModel):
    allow_recovery: bool = Field(default=True, strict=True)


def validate_thermal_control(scene, cameras):
    for actor in cameras:
        network = (
            scene["definition"]
            .get("spacecraft_bus", {})
            .get(actor, {})
            .get("thermal_network")
        )
        if not network or not network.get("nodes"):
            raise ValueError("thermal control requires declared native thermal nodes")
        for node in network["nodes"].values():
            if (
                not {"cold_trip_k", "cold_resume_k", "trip_k", "resume_k"}
                <= node.keys()
            ):
                raise ValueError(
                    "thermal control requires explicit cold/hot limits for every node"
                )


def thermal_observation(runtime, cameras, models, allow_recovery):
    actors = {}
    for actor in cameras:
        local = runtime.observe(actor)["actors"][actor]
        bus = local["spacecraft_bus"]
        state = bus["thermal_network"]
        model = models[actor]
        network = model.thermal_network
        nodes = {}
        for name, limit in sorted(network.nodes.items()):
            temperature = state["temperatures_k"][name]
            nodes[name] = {
                "temperature_k": temperature,
                "cold_trip_k": limit.cold_trip_k,
                "cold_resume_k": limit.cold_resume_k,
                "hot_resume_k": limit.resume_k,
                "hot_trip_k": limit.trip_k,
                "within_trip_limits": limit.cold_trip_k < temperature < limit.trip_k,
                "within_recovery_limits": limit.cold_resume_k
                <= temperature
                <= limit.resume_k,
                "heater_requested": state["heater_requested"][name],
                "heater_power_w": state["heater_power_w"][name],
                "heater_rated_power_w": limit.heater_power_w,
                "heater_priority": limit.heater_priority,
                "heater_on_below_k": limit.heater_on_below_k,
                "heater_off_above_k": limit.heater_off_above_k,
                "heater_dc_energy_j": state["ledgers"]["heater_node_j"][name],
                "balance_error_j": state["node_balance_error_j"][name],
            }
        thermal_or_soc_latch = all(
            reason.startswith(("undertemperature:", "overtemperature:"))
            or reason in {"overtemperature", "low_soc"}
            for reason in bus["safe_reasons"]
        )
        ready = (
            bus["safe"]
            and thermal_or_soc_latch
            and not bus["faults"]
            and local["soc"] >= model.power.recovery_soc
            and all(n["within_recovery_limits"] for n in nodes.values())
        )
        actors[actor] = {
            "model_id": network.model_id,
            "parameter_status": network.parameter_status,
            "nodes": nodes,
            "safe": bus["safe"],
            "safe_reasons": list(bus["safe_reasons"]),
            "thermal_or_soc_latch": thermal_or_soc_latch,
            "faults": list(bus["faults"]),
            "soc": local["soc"],
            "recovery_soc": model.power.recovery_soc,
            "recovery_permitted": bool(allow_recovery and ready),
            "recovery_conditions_met": bool(ready),
            "heater_power_w": sum(state["heater_power_w"].values()),
            "heater_dc_energy_j": state["ledgers"]["heater_dc_energy_j"],
            "heater_min_soc": network.heater_min_soc,
            "max_load_w": model.power.max_load_w,
        }
    return {
        "schema": "space-env.thermal-control-observation/1",
        "actors": actors,
        "allow_recovery": allow_recovery,
        "scope": "Current native node temperatures, declared limits and paid ideal thermostats. Recovery clears only the safe latch after native fault/temperature/SOC checks; no temperature reset, repair or calibrated hardware diagnosis.",
    }
