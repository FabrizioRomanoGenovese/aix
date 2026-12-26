import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("org.jetbrains.kotlin.plugin.serialization")
}

android {
    namespace = "org.nigredo.aix"
    compileSdk = 35

    defaultConfig {
        applicationId = "org.nigredo.aix"
        minSdk = 29
        targetSdk = 35
        versionCode = 21
        versionName = "0.6.7"
    }

    signingConfigs {
        create("aix") {
            // Generated locally by build-nix.sh on first build (not committed).
            storeFile = rootProject.file("keystore/aix.jks")
            storePassword = System.getenv("AIX_KEYSTORE_PASSWORD") ?: "aix-local"
            keyAlias = "aix"
            keyPassword = System.getenv("AIX_KEYSTORE_PASSWORD") ?: "aix-local"
        }
    }

    buildTypes {
        getByName("debug") { signingConfig = signingConfigs.getByName("aix") }
        getByName("release") {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("aix")
        }
    }

    buildFeatures { compose = true }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    lint {
        checkReleaseBuilds = false
        abortOnError = false
    }
}

base { archivesName.set("aix") }

kotlin { compilerOptions { jvmTarget.set(JvmTarget.JVM_17) } }

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2025.02.00")
    implementation(composeBom)
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
    implementation("androidx.activity:activity-compose:1.10.0")
    implementation("androidx.navigation:navigation-compose:2.8.7")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.8.7")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.8.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.1")
    implementation("io.coil-kt:coil-compose:2.7.0")
    implementation("com.journeyapps:zxing-android-embedded:4.3.0")
}
