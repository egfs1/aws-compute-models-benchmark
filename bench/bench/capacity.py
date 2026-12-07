"""Capacidade dos conteineres: numero de tarefas (Fargate e EC2) e de instancias (EC2).

No inicio do bloco do EC2, o ASG sobe de uma vez todas as instancias que o bloco vai usar; entre os
testes muda so o numero de tarefas. Cada troca espera o servico estavel e o target group com todas as
tarefas saudaveis e nenhuma em drenagem. No fim do bloco tudo volta a zero, primeiro as tarefas.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from functools import cached_property

POLL_S = 5
TIMEOUT_S = 15 * 60


@dataclass
class ContainerEndpoint:
    model: str
    url: str
    cluster: str
    service: str
    target_group_arn: str
    asg: str | None = None


def resolve(cloud, model: str) -> ContainerEndpoint:
    out = cloud.outputs(model)
    return ContainerEndpoint(
        model=model,
        url=out["Url"].rstrip("/"),
        cluster=out["ClusterName"],
        service=out["ServiceName"],
        target_group_arn=out["TargetGroupArn"],
        asg=out.get("AsgName"),
    )


class ContainerCapacity:
    def __init__(self, cloud, log=print, poll_s: float = POLL_S, timeout_s: float = TIMEOUT_S):
        # Clientes criados no primeiro uso: janelas so de Lambda nao abrem nenhum.
        self._cloud = cloud
        self.log = log
        self.poll_s = poll_s
        self.timeout_s = timeout_s

    @cached_property
    def ecs(self):
        return self._cloud.client("ecs")

    @cached_property
    def elbv2(self):
        return self._cloud.client("elbv2")

    @cached_property
    def autoscaling(self):
        return self._cloud.client("autoscaling")

    def _wait(self, what: str, check) -> float:
        t0 = time.time()
        while True:
            done, state = check()
            if done:
                return round(time.time() - t0, 1)
            if time.time() - t0 > self.timeout_s:
                raise TimeoutError(f"{what}: nao estabilizou em {self.timeout_s / 60:.0f} min ({state})")
            time.sleep(self.poll_s)

    # Instancias (so EC2)
    def registered_instances(self, ep: ContainerEndpoint) -> list[str]:
        arns = self.ecs.list_container_instances(cluster=ep.cluster, status="ACTIVE").get("containerInstanceArns", [])
        return arns

    def set_instances(self, ep: ContainerEndpoint, n: int) -> dict:
        self.autoscaling.set_desired_capacity(AutoScalingGroupName=ep.asg, DesiredCapacity=n, HonorCooldown=False)
        info = {"instances": n}
        if n > 0:
            info["instances_wait_s"] = self._wait(
                f"{n} instancias registradas no cluster {ep.cluster}",
                lambda: (len(self.registered_instances(ep)) >= n, len(self.registered_instances(ep))),
            )
            info["instances_detail"] = self.describe_instances(ep)
        return info

    def describe_instances(self, ep: ContainerEndpoint) -> list[dict]:
        arns = self.registered_instances(ep)
        if not arns:
            return []
        res = self.ecs.describe_container_instances(cluster=ep.cluster, containerInstances=arns)
        out = []
        for ci in res["containerInstances"]:
            attrs = {a["name"]: a.get("value") for a in ci.get("attributes", [])}
            out.append({
                "ec2_instance_id": ci["ec2InstanceId"],
                "ami_id": attrs.get("ecs.ami-id"),
                "instance_type": attrs.get("ecs.instance-type"),
                "availability_zone": attrs.get("ecs.availability-zone"),
                "agent_version": ci.get("versionInfo", {}).get("agentVersion"),
            })
        return out

    # Tarefas
    def _service(self, ep: ContainerEndpoint) -> dict:
        return self.ecs.describe_services(cluster=ep.cluster, services=[ep.service])["services"][0]

    def _targets(self, ep: ContainerEndpoint) -> list[dict]:
        return self.elbv2.describe_target_health(TargetGroupArn=ep.target_group_arn)["TargetHealthDescriptions"]

    def _stable(self, ep: ContainerEndpoint, n: int):
        svc = self._service(ep)
        targets = self._targets(ep)
        states = [t["TargetHealth"]["State"] for t in targets]
        healthy = states.count("healthy")
        state = {
            "desired": svc["desiredCount"], "running": svc["runningCount"], "pending": svc["pendingCount"],
            "deployments": len(svc["deployments"]), "targets": states,
        }
        done = (svc["runningCount"] == n and svc["pendingCount"] == 0 and len(svc["deployments"]) == 1
                and healthy == n and len(states) == n)
        return done, state

    def set_tasks(self, ep: ContainerEndpoint, n: int) -> dict:
        current = self._service(ep)["desiredCount"]
        info: dict = {"tasks": n, "tasks_before": current}
        if current != n:
            self.ecs.update_service(cluster=ep.cluster, service=ep.service, desiredCount=n)
        # Mesmo sem mudanca, confere que esta estavel (nenhuma tarefa em drenagem ou subindo).
        info["tasks_wait_s"] = self._wait(f"{n} tarefas saudaveis em {ep.service}", lambda: self._stable(ep, n))
        if n > 0:
            arns = self.ecs.list_tasks(cluster=ep.cluster, serviceName=ep.service, desiredStatus="RUNNING")["taskArns"]
            tasks = self.ecs.describe_tasks(cluster=ep.cluster, tasks=arns)["tasks"] if arns else []
            info["tasks_detail"] = [{
                "task_id": t["taskArn"].rsplit("/", 1)[-1],
                "started_at": str(t.get("startedAt")),
                "image_digest": next((c.get("imageDigest") for c in t.get("containers", [])), None),
                "platform_version": t.get("platformVersion"),
                "container_instance": t.get("containerInstanceArn", "").rsplit("/", 1)[-1] or None,
                "availability_zone": t.get("availabilityZone"),
            } for t in tasks]
        return info

    def release(self, ep: ContainerEndpoint) -> None:
        """Fim do bloco: zera as tarefas, espera, e depois desliga as instancias do EC2."""
        self.ecs.update_service(cluster=ep.cluster, service=ep.service, desiredCount=0)
        try:
            self._wait(f"zero tarefas em {ep.service}", lambda: self._stable(ep, 0))
        finally:
            if ep.asg:
                self.autoscaling.set_desired_capacity(AutoScalingGroupName=ep.asg, DesiredCapacity=0, HonorCooldown=False)
        self.log(f"{ep.model}: capacidade zerada")
