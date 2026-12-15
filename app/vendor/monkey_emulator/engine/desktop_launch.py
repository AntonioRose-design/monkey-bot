"""Visible experimental guest window using the existing QEMU engine."""
from engine.qemu_launch import launch_command

def desktop_command(qemu, disk, **options):
    command = launch_command(qemu, disk, **options)
    command[command.index('-display') + 1] = 'gtk'
    command.extend(['-device', 'virtio-vga'])
    return command
