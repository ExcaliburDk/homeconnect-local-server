from setuptools import find_packages, setup

setup(
    name="homeconnect-local",
    version="1.0.0",
    packages=find_packages(include=["homeconnect_local", "homeconnect_local.*"]),
    include_package_data=True,
    package_data={"homeconnect_local": ["static/*"]},
    entry_points={
        "console_scripts": [
            "homeconnect-local=homeconnect_local.__main__:main",
        ],
    },
)
